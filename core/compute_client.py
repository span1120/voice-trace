"""声鉴 VoiceTrace · 远程算力 API 客户端。

主软件（本机 Web/便携版）通过本模块把离线文件检测与同曲鉴定提交给独立算力节点：
    POST /api/v1/compute/jobs            multipart: file, mode
    GET  /api/v1/compute/jobs/{id}       status + events + artifact_names
    GET  /api/v1/compute/jobs/{id}/result
    GET  /api/v1/compute/jobs/{id}/artifacts/{name}
    DELETE /api/v1/compute/jobs/{id}
    POST /api/v1/compute/same-song       multipart: file_a, file_b, conditions
    GET  /api/v1/compute/same-song/{id}
    GET  /api/v1/compute/same-song/{id}/result

鉴权：Authorization: Bearer <API Key>。所有往返均不记录或回显 API Key。
"""
from __future__ import annotations

import copy
import json
import logging
import os
import time
from pathlib import Path
from typing import Any, Callable

import requests

from .compute_config import normalize_api_url
from .same_song_mix import SAME_MIX_ARTIFACT_NAMES

log = logging.getLogger("voicetrace.compute_client")

COMPUTE_API_VERSION = 1
ARTIFACT_NAMES = ("spectrogram.png", "visual_contact.png", "av_sync.png")
DEFAULT_TIMEOUT = float(os.environ.get("VOICETRACE_COMPUTE_JOB_TIMEOUT", "7200") or 7200)


class ComputeClientError(RuntimeError):
    """远程算力调用失败（网络、鉴权、排队、任务错误等），message 面向用户可读。"""


def _detail_from_response(resp: requests.Response) -> str:
    try:
        data = resp.json()
        if isinstance(data, dict):
            d = data.get("detail") or data.get("message") or data.get("error")
            if isinstance(d, str) and d.strip():
                return d.strip()
            if d is not None:
                return json.dumps(d, ensure_ascii=False)[:300]
    except Exception:
        pass
    try:
        txt = (resp.text or "").strip()
        if txt:
            return txt[:300]
    except Exception:
        pass
    return f"HTTP {resp.status_code}"


class RemoteComputeClient:
    """轻量 HTTP 客户端；同一实例可用于多轮轮询。"""

    def __init__(self, api_url: str, api_key: str, *, default_timeout: float = 15.0):
        url = normalize_api_url(api_url)
        if not url:
            raise ComputeClientError("尚未填写远程算力 API 地址")
        key = str(api_key or "").strip()
        if not key:
            raise ComputeClientError("尚未填写远程算力 API Key")
        self.api_url = url
        self._api_key = key
        self.default_timeout = float(default_timeout)
        self.session = requests.Session()
        self.session.headers.update({"Authorization": f"Bearer {key}", "User-Agent": "VoiceTrace-Client/1.18"})

    # ------------------------------------------------------------------ #
    # 基础请求
    # ------------------------------------------------------------------ #
    def _url(self, path: str) -> str:
        return self.api_url + path

    def _request(self, method: str, path: str, *, timeout: float | None = None, **kwargs) -> requests.Response:
        t = self.default_timeout if timeout is None else timeout
        try:
            resp = self.session.request(method, self._url(path), timeout=t, allow_redirects=False, **kwargs)
        except requests.Timeout as e:
            raise ComputeClientError(f"连接远程算力节点超时（{self.api_url}）：请检查网络、防火墙与节点是否在运行") from e
        except requests.ConnectionError as e:
            raise ComputeClientError(f"无法连接远程算力节点（{self.api_url}）：{type(e).__name__}；请确认节点已启动、地址与端口正确") from e
        except requests.RequestException as e:
            raise ComputeClientError(f"远程算力请求失败（{self.api_url}）：{type(e).__name__}: {e}") from e
        if resp.status_code in (301, 302, 303, 307, 308):
            raise ComputeClientError("远程算力节点返回了重定向；请填写最终可访问的 API 地址（建议 HTTPS 反向代理直达）")
        if resp.status_code == 401:
            raise ComputeClientError("远程算力节点拒绝访问（401）：API Key 不正确或已更换")
        if resp.status_code == 403:
            raise ComputeClientError(f"远程算力节点拒绝访问（403）：{_detail_from_response(resp)}")
        if resp.status_code == 404:
            raise ComputeClientError(f"远程算力接口不存在（404）：{_detail_from_response(resp)}；请确认节点版本为 v1.18+ 且地址无多余路径")
        if resp.status_code == 413:
            raise ComputeClientError(f"远程算力节点拒绝文件（文件过大）：{_detail_from_response(resp)}")
        if resp.status_code == 429 or resp.status_code == 503:
            raise ComputeClientError(f"远程算力节点暂时繁忙：{_detail_from_response(resp)}")
        if resp.status_code >= 400:
            raise ComputeClientError(f"远程算力节点返回错误（HTTP {resp.status_code}）：{_detail_from_response(resp)}")
        return resp

    # ------------------------------------------------------------------ #
    # API
    # ------------------------------------------------------------------ #
    def health(self, timeout: float = 4.0) -> dict[str, Any]:
        resp = self._request("GET", "/api/v1/compute/health", timeout=(3.0, timeout))
        try:
            data = resp.json()
        except Exception as e:  # noqa: BLE001
            raise ComputeClientError("远程算力节点返回的 health 不是合法 JSON") from e
        if not isinstance(data, dict) or "version" not in data:
            raise ComputeClientError("远程算力节点返回了无法识别的响应（可能不是 VoiceTrace 算力节点）")
        return data

    def submit_job(self, source: Path, filename: str, mode: str = "auto") -> dict[str, Any]:
        mode = mode if mode in ("auto", "speech", "song") else "auto"
        source = Path(source)
        try:
            with open(source, "rb") as f:
                resp = self._request(
                    "POST", "/api/v1/compute/jobs",
                    timeout=(5.0, 1800.0),
                    data={"mode": mode},
                    files={"file": (filename or source.name, f, "application/octet-stream")},
                )
        except OSError as e:
            raise ComputeClientError(f"读取待上传文件失败：{e}") from e
        data = self._json(resp, "提交远程任务")
        if not data.get("job_id"):
            raise ComputeClientError("远程算力节点未返回任务编号")
        return data

    def get_job(self, job_id: str, timeout: float = 15.0) -> dict[str, Any]:
        resp = self._request("GET", f"/api/v1/compute/jobs/{job_id}", timeout=(3.0, timeout))
        return self._json(resp, "查询远程任务状态")

    def get_result(self, job_id: str, timeout: float = 120.0) -> dict[str, Any]:
        resp = self._request("GET", f"/api/v1/compute/jobs/{job_id}/result", timeout=(3.0, timeout))
        data = self._json(resp, "获取远程检测结果")
        if not isinstance(data, dict) or "verdict" not in data:
            raise ComputeClientError("远程算力节点返回的结果结构不完整")
        return data

    def download_artifact(self, job_id: str, name: str, dest: Path, timeout: float = 120.0) -> Path:
        if name not in ARTIFACT_NAMES:
            raise ComputeClientError(f"不支持的远程产物名：{name}")
        dest = Path(dest)
        dest.parent.mkdir(parents=True, exist_ok=True)
        tmp = dest.with_name(dest.name + ".part")
        try:
            with self._request(
                "GET", f"/api/v1/compute/jobs/{job_id}/artifacts/{name}",
                timeout=(3.0, timeout), stream=True,
            ) as resp:
                with open(tmp, "wb") as f:
                    for chunk in resp.iter_content(1024 * 256):
                        if chunk:
                            f.write(chunk)
            if not tmp.exists() or tmp.stat().st_size <= 0:
                raise ComputeClientError(f"远程产物 {name} 为空")
            os.replace(tmp, dest)
            return dest
        except Exception:
            try:
                tmp.unlink(missing_ok=True)
            except Exception:
                pass
            raise

    def delete_job(self, job_id: str, timeout: float = 10.0) -> None:
        self._request("DELETE", f"/api/v1/compute/jobs/{job_id}", timeout=(3.0, timeout))

    def download_same_artifact(self, same_id: str, name: str, dest: Path, timeout: float = 180.0) -> Path:
        """下载同曲鉴定节点回传的拼合试听/分轨音频（v1.22+；旧节点不会返回这些产物名）。"""
        if name not in SAME_MIX_ARTIFACT_NAMES:
            raise ComputeClientError(f"不支持的同曲分轨产物名：{name}")
        dest = Path(dest)
        dest.parent.mkdir(parents=True, exist_ok=True)
        tmp = dest.with_name(dest.name + ".part")
        try:
            with self._request(
                "GET", f"/api/v1/compute/same-song/{same_id}/artifacts/{name}",
                timeout=(3.0, timeout), stream=True,
            ) as resp:
                with open(tmp, "wb") as f:
                    for chunk in resp.iter_content(1024 * 256):
                        if chunk:
                            f.write(chunk)
            if not tmp.exists() or tmp.stat().st_size <= 1000:
                raise ComputeClientError(f"远程同曲分轨 {name} 为空")
            os.replace(tmp, dest)
            return dest
        except Exception:
            try:
                tmp.unlink(missing_ok=True)
            except Exception:
                pass
            raise

    def submit_same_song(self, source_a: Path, source_b: Path, filename_a: str, filename_b: str,
                         conditions: dict[str, Any] | None = None) -> dict[str, Any]:
        fa = Path(source_a)
        fb = Path(source_b)
        fh_a = fh_b = None
        try:
            fh_a = open(fa, "rb")
            fh_b = open(fb, "rb")
            files = {
                "file_a": (filename_a or fa.name, fh_a, "application/octet-stream"),
                "file_b": (filename_b or fb.name, fh_b, "application/octet-stream"),
            }
            resp = self._request(
                "POST", "/api/v1/compute/same-song",
                timeout=(5.0, 1800.0),
                data={"conditions": json.dumps(conditions or {}, ensure_ascii=False)},
                files=files,
            )
        except OSError as e:
            raise ComputeClientError(f"读取待上传文件失败：{e}") from e
        finally:
            for fh in (fh_a, fh_b):
                try:
                    if fh is not None:
                        fh.close()
                except Exception:
                    pass
        data = self._json(resp, "提交远程同曲鉴定")
        if not data.get("same_id"):
            raise ComputeClientError("远程算力节点未返回同曲鉴定任务编号")
        return data

    def get_same_job(self, same_id: str, timeout: float = 15.0) -> dict[str, Any]:
        resp = self._request("GET", f"/api/v1/compute/same-song/{same_id}", timeout=(3.0, timeout))
        return self._json(resp, "查询远程同曲鉴定状态")

    def get_same_result(self, same_id: str, timeout: float = 120.0) -> dict[str, Any]:
        resp = self._request("GET", f"/api/v1/compute/same-song/{same_id}/result", timeout=(3.0, timeout))
        data = self._json(resp, "获取远程同曲鉴定结果")
        if not isinstance(data, dict) or "verdict" not in data:
            raise ComputeClientError("远程算力节点返回的同曲鉴定结果结构不完整")
        return data

    def delete_same_job(self, same_id: str, timeout: float = 10.0) -> None:
        self._request("DELETE", f"/api/v1/compute/same-song/{same_id}", timeout=(3.0, timeout))

    @staticmethod
    def _json(resp: requests.Response, what: str) -> dict[str, Any]:
        try:
            data = resp.json()
        except Exception as e:  # noqa: BLE001
            raise ComputeClientError(f"{what}失败：节点返回的不是合法 JSON") from e
        if not isinstance(data, dict):
            raise ComputeClientError(f"{what}失败：节点返回了非对象 JSON")
        return data

    # ------------------------------------------------------------------ #
    # 轮询等待
    # ------------------------------------------------------------------ #
    def wait_job(self, job_id: str, *, on_event: Callable[[dict[str, Any]], None] | None = None,
                 poll_interval: float = 0.7, timeout: float | None = None) -> tuple[dict[str, Any], dict[str, Any]]:
        deadline = time.time() + float(DEFAULT_TIMEOUT if timeout is None else timeout)
        seen = 0
        while True:
            st = self.get_job(job_id)
            events = st.get("events") or []
            if isinstance(events, list):
                for ev in events[seen:]:
                    if isinstance(ev, dict) and on_event:
                        on_event(ev)
                seen = len(events)
            status = str(st.get("status") or "").lower()
            if status == "done":
                result = self.get_result(job_id)
                return st, result
            if status == "error":
                raise ComputeClientError(f"远程算力任务失败：{st.get('error') or '节点未返回错误详情'}")
            if time.time() > deadline:
                raise ComputeClientError(f"等待远程算力任务超时（>{int(timeout or DEFAULT_TIMEOUT)} 秒）；任务可能仍在节点运行，请稍后查看节点日志")
            time.sleep(max(0.1, poll_interval))

    def wait_same_song(self, same_id: str, *, on_event: Callable[[dict[str, Any]], None] | None = None,
                       poll_interval: float = 0.8, timeout: float | None = None) -> tuple[dict[str, Any], dict[str, Any]]:
        deadline = time.time() + float(DEFAULT_TIMEOUT if timeout is None else timeout)
        seen = 0
        while True:
            st = self.get_same_job(same_id)
            events = st.get("events") or []
            if isinstance(events, list):
                for ev in events[seen:]:
                    if isinstance(ev, dict) and on_event:
                        on_event(ev)
                seen = len(events)
            status = str(st.get("status") or "").lower()
            if status == "done":
                result = self.get_same_result(same_id)
                return st, result
            if status == "error":
                raise ComputeClientError(f"远程同曲鉴定失败：{st.get('error') or '节点未返回错误详情'}")
            if time.time() > deadline:
                raise ComputeClientError(f"等待远程同曲鉴定超时（>{int(timeout or DEFAULT_TIMEOUT)} 秒）")
            time.sleep(max(0.1, poll_interval))


# --------------------------------------------------------------------------- #
# 健康探测与结果改写
# --------------------------------------------------------------------------- #
def probe_health(api_url: str, api_key: str, timeout: float = 3.0) -> dict[str, Any]:
    """探测节点健康状态；成功返回节点 health（含 __latency_ms），失败抛 ComputeClientError。"""
    try:
        url = normalize_api_url(api_url)
    except Exception as e:  # noqa: BLE001
        raise ComputeClientError(str(e)) from e
    if not url:
        raise ComputeClientError("尚未填写远程算力 API 地址")
    client = RemoteComputeClient(url, api_key, default_timeout=timeout)
    t0 = time.time()
    h = client.health(timeout=timeout)
    lat = round((time.time() - t0) * 1000.0, 1)
    out = dict(h)
    out["__latency_ms"] = lat
    return out


def _replace_job_refs(obj: Any, remote_id: str, local_id: str) -> Any:
    if isinstance(obj, str):
        return obj.replace(f"/api/jobs/{remote_id}", f"/api/jobs/{local_id}")
    if isinstance(obj, list):
        return [_replace_job_refs(x, remote_id, local_id) for x in obj]
    if isinstance(obj, dict):
        return {k: _replace_job_refs(v, remote_id, local_id) for k, v in obj.items()}
    return obj


def _replace_same_refs(obj: Any, remote_id: str, local_id: str) -> Any:
    if isinstance(obj, str):
        return obj.replace(f"/api/same-song/{remote_id}", f"/api/same-song/{local_id}")
    if isinstance(obj, list):
        return [_replace_same_refs(x, remote_id, local_id) for x in obj]
    if isinstance(obj, dict):
        return {k: _replace_same_refs(v, remote_id, local_id) for k, v in obj.items()}
    return obj


def rewrite_remote_result(result: dict[str, Any], remote_job_id: str, local_job_id: str) -> dict[str, Any]:
    """把节点结果中的任务号与 `/api/jobs/{remote}` 链接改写为本机任务，避免串任务。"""
    out = _replace_job_refs(copy.deepcopy(result), remote_job_id, local_job_id)
    out["job_id"] = local_job_id
    return out


def rewrite_remote_same_result(result: dict[str, Any], remote_same_id: str, local_same_id: str) -> dict[str, Any]:
    out = _replace_same_refs(copy.deepcopy(result), remote_same_id, local_same_id)
    out["id"] = local_same_id
    return out


def _relay_event(emit: Callable[[dict[str, Any]], None], ev: dict[str, Any]) -> None:
    if not isinstance(ev, dict):
        return
    clean = {k: v for k, v in ev.items() if k != "ts"}
    try:
        emit(clean)
    except Exception:
        pass


def run_remote_file_job(
    *,
    job_id: str,
    workdir: Path,
    source: Path,
    filename: str,
    mode: str,
    settings: dict[str, Any],
    emit: Callable[[dict[str, Any]], None],
) -> dict[str, Any]:
    """在远程算力节点执行一次完整文件检测并把结果/产物落盘到本机任务目录。"""
    workdir = Path(workdir)
    api_url = settings.get("api_url") or ""
    client = RemoteComputeClient(api_url, settings.get("api_key") or "")
    emit({"type": "progress", "stage": "remote", "pct": 1,
          "label": f"远程算力 API：正在把原文件上传到 {api_url} …"})
    sub = client.submit_job(Path(source), filename, mode)
    remote_id = str(sub["job_id"])
    emit({"type": "progress", "stage": "remote", "pct": 3,
          "label": f"远程算力：已提交任务 {remote_id}，等待节点推理…"})
    status, result = client.wait_job(remote_id, on_event=lambda ev: _relay_event(emit, ev))

    local_artifacts: list[str] = []
    names = status.get("artifact_names") if isinstance(status.get("artifact_names"), list) else []
    for name in names:
        if name not in ARTIFACT_NAMES:
            continue
        try:
            client.download_artifact(remote_id, name, workdir / name)
            local_artifacts.append(name)
        except Exception as e:  # noqa: BLE001
            log.warning("远程产物下载失败 %s/%s: %s", remote_id, name, e)

    out = rewrite_remote_result(result, remote_id, job_id)
    out["spectrogram_url"] = (
        f"/api/jobs/{job_id}/spectrogram.png"
        if out.get("spectrogram_ok") and (workdir / "spectrogram.png").exists()
        else None
    )
    out["audio_url"] = f"/api/jobs/{job_id}/audio"
    engine = out.get("engine") if isinstance(out.get("engine"), dict) else {}
    engine["compute_backend"] = "remote"
    engine["compute_node"] = {
        "api_url": api_url,
        "node_name": (status.get("node_name") or out.get("compute_node_name") or ""),
        "remote_job_id": remote_id,
    }
    out["engine"] = engine
    out["compute"] = {
        "backend": "remote",
        "api_url": api_url,
        "node_name": (status.get("node_name") or ""),
        "remote_job_id": remote_id,
        "artifact_names": local_artifacts,
        "remote_elapsed_seconds": status.get("elapsed_seconds"),
        "outputs_deleted_on_node": True,
    }
    tmp = workdir / "result.json.tmp"
    tmp.write_text(json.dumps(out, ensure_ascii=False, indent=1), encoding="utf-8")
    os.replace(tmp, workdir / "result.json")
    deleted_on_node = False
    # 结果与图像已取回，本机证据切片由原文件本地生成；通知节点清理临时数据（失败不影响结果）。
    try:
        client.delete_job(remote_id)
        deleted_on_node = True
    except Exception as e:  # noqa: BLE001
        log.info("远程任务清理请求失败（节点会按保留时间自动清理）：%s", e)
    out["compute"]["outputs_deleted_on_node"] = deleted_on_node
    out["engine"]["compute_node"]["outputs_deleted_on_node"] = deleted_on_node
    # 重新落盘一次，记录真实清理状态
    tmp.write_text(json.dumps(out, ensure_ascii=False, indent=1), encoding="utf-8")
    os.replace(tmp, workdir / "result.json")
    return out