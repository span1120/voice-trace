// 声鉴 VoiceTrace · macOS 系统音频采集助手（Core Audio Process Tap，macOS 14.2+）
// 用法：
//   VoiceTraceAudioHelper --list
//   VoiceTraceAudioHelper --capture --pids 123,456
// 输出协议：
//   stdout 第一行：READY {"sample_rate":48000,"channels":1} 或 ERROR {"message":"..."}
//   之后：小端 Float32 单声道 PCM 连续流（原生采样率，由 Python 侧重采样到 16 kHz）

import Foundation
import AppKit
import AVFoundation
import CoreAudio
import AudioToolbox

func emitJSONLine(_ prefix: String, _ object: [String: Any]) {
    let data = (try? JSONSerialization.data(withJSONObject: object, options: [])) ?? Data("{}".utf8)
    let text = String(data: data, encoding: .utf8) ?? "{}"
    let line = "\(prefix) \(text)\n"
    if let bytes = line.data(using: .utf8) {
        FileHandle.standardOutput.write(bytes)
    }
}

func fail(_ message: String) -> Never {
    emitJSONLine("ERROR", ["message": message])
    exit(1)
}

@available(macOS 14.2, *)
func translatePIDToProcessObject(_ pid: pid_t) -> AudioObjectID? {
    var address = AudioObjectPropertyAddress(
        mSelector: kAudioHardwarePropertyTranslatePIDToProcessObject,
        mScope: kAudioObjectPropertyScopeGlobal,
        mElement: kAudioObjectPropertyElementMain
    )
    var qualifier = pid
    var process = AudioObjectID(kAudioObjectUnknown)
    var size = UInt32(MemoryLayout<AudioObjectID>.size)
    let status = AudioObjectGetPropertyData(
        AudioObjectID(kAudioObjectSystemObject),
        &address,
        UInt32(MemoryLayout<pid_t>.size),
        &qualifier,
        &size,
        &process
    )
    if status != noErr || process == AudioObjectID(kAudioObjectUnknown) {
        return nil
    }
    return process
}

@available(macOS 14.2, *)
func listApps() -> [[String: Any]] {
    let apps = NSWorkspace.shared.runningApplications.filter { app in
        app.activationPolicy == .regular && !app.isTerminated && app.processIdentifier > 0
    }
    var out: [[String: Any]] = []
    for app in apps {
        let pid = app.processIdentifier
        let name = (app.localizedName ?? app.bundleIdentifier ?? "应用 \(pid)").trimmingCharacters(in: .whitespacesAndNewlines)
        let active = translatePIDToProcessObject(pid) != nil
        out.append([
            "pid": Int(pid),
            "name": name.isEmpty ? "应用 \(pid)" : name,
            "bundle_id": app.bundleIdentifier ?? "",
            "active": active
        ])
    }
    out.sort { a, b in
        let aa = (a["active"] as? Bool) ?? false
        let bb = (b["active"] as? Bool) ?? false
        if aa != bb { return aa && !bb }
        let an = ((a["name"] as? String) ?? "").lowercased()
        let bn = ((b["name"] as? String) ?? "").lowercased()
        if an != bn { return an < bn }
        return ((a["pid"] as? Int) ?? 0) < ((b["pid"] as? Int) ?? 0)
    }
    return out
}

@available(macOS 14.2, *)
final class TapCapture {
    private var tapID = AudioObjectID(kAudioObjectUnknown)
    private var aggregateID = AudioObjectID(kAudioObjectUnknown)
    private var ioProcID: AudioDeviceIOProcID?
    private var tapDescription: CATapDescription?
    private var format = AudioStreamBasicDescription()
    private let lock = NSLock()
    private var pending = Data()
    private var running = false
    private let writerQueue = DispatchQueue(label: "com.voicetrace.audio.writer", qos: .utility)
    private let ioQueue = DispatchQueue(label: "com.voicetrace.audio.io", qos: .userInteractive)

    func start(processIDs: [AudioObjectID]) throws {
        let tap = CATapDescription(stereoMixdownOfProcesses: processIDs)
        tap.uuid = UUID()
        tap.isPrivate = true
        tap.muteBehavior = .unmuted
        tap.name = "VoiceTrace"
        self.tapDescription = tap

        var newTap = AudioObjectID(kAudioObjectUnknown)
        var status = AudioHardwareCreateProcessTap(tap, &newTap)
        guard status == noErr else {
            throw NSError(domain: "VoiceTraceAudio", code: Int(status), userInfo: [NSLocalizedDescriptionKey: "创建 Core Audio Tap 失败（OSStatus \(status)）"])
        }
        self.tapID = newTap

        // 读取 Tap 输出格式（通常为 44.1/48 kHz Float32）
        var fmt = AudioStreamBasicDescription()
        var addr = AudioObjectPropertyAddress(
            mSelector: kAudioTapPropertyFormat,
            mScope: kAudioObjectPropertyScopeGlobal,
            mElement: kAudioObjectPropertyElementMain
        )
        var size = UInt32(MemoryLayout<AudioStreamBasicDescription>.size)
        let fmtStatus = AudioObjectGetPropertyData(newTap, &addr, 0, nil, &size, &fmt)
        if fmtStatus != noErr || fmt.mSampleRate <= 0 {
            fmt = AudioStreamBasicDescription(
                mSampleRate: 48000,
                mFormatID: kAudioFormatLinearPCM,
                mFormatFlags: kAudioFormatFlagIsFloat | kAudioFormatFlagsNativeEndian | kAudioFormatFlagIsPacked,
                mBytesPerPacket: 4,
                mFramesPerPacket: 1,
                mBytesPerFrame: 4,
                mChannelsPerFrame: 1,
                mBitsPerChannel: 32,
                mReserved: 0
            )
        }
        self.format = fmt

        let aggregateDescription: [String: Any] = [
            kAudioAggregateDeviceNameKey: "VoiceTrace Process Tap",
            kAudioAggregateDeviceUIDKey: UUID().uuidString,
            kAudioAggregateDeviceIsPrivateKey: true,
            kAudioAggregateDeviceIsStackedKey: true,
            kAudioAggregateDeviceSubDeviceListKey: [],
            kAudioAggregateDeviceTapListKey: [
                [
                    kAudioSubTapUIDKey: tap.uuid.uuidString,
                    kAudioSubTapDriftCompensationKey: true
                ]
            ],
            kAudioAggregateDeviceTapAutoStartKey: true
        ]
        var newAggregate = AudioObjectID(kAudioObjectUnknown)
        status = AudioHardwareCreateAggregateDevice(aggregateDescription as CFDictionary, &newAggregate)
        guard status == noErr else {
            cleanup()
            throw NSError(domain: "VoiceTraceAudio", code: Int(status), userInfo: [NSLocalizedDescriptionKey: "创建聚合设备失败（OSStatus \(status)）"])
        }
        self.aggregateID = newAggregate

        // 尽量读取聚合设备实际输入格式，拿不到则沿用 Tap 格式
        var aggFmt = AudioStreamBasicDescription()
        var aggAddr = AudioObjectPropertyAddress(
            mSelector: kAudioDevicePropertyStreamFormat,
            mScope: kAudioDevicePropertyScopeInput,
            mElement: kAudioObjectPropertyElementMain
        )
        var aggSize = UInt32(MemoryLayout<AudioStreamBasicDescription>.size)
        if AudioObjectGetPropertyData(newAggregate, &aggAddr, 0, nil, &aggSize, &aggFmt) == noErr, aggFmt.mSampleRate > 0, aggFmt.mChannelsPerFrame > 0 {
            self.format = aggFmt
        }

        var proc: AudioDeviceIOProcID?
        status = AudioDeviceCreateIOProcIDWithBlock(&proc, newAggregate, ioQueue) { [weak self] _, inInputData, _, _, _ in
            self?.handleInput(inInputData)
        }
        guard status == noErr, let proc else {
            cleanup()
            throw NSError(domain: "VoiceTraceAudio", code: Int(status), userInfo: [NSLocalizedDescriptionKey: "创建音频回调失败（OSStatus \(status)）"])
        }
        self.ioProcID = proc

        self.running = true
        status = AudioDeviceStart(newAggregate, proc)
        guard status == noErr else {
            cleanup()
            throw NSError(domain: "VoiceTraceAudio", code: Int(status), userInfo: [NSLocalizedDescriptionKey: "启动音频采集失败（OSStatus \(status)）"])
        }
    }

    /// 在 READY 状态行输出之后再启动 stdout 写入线程，保证文本协议行一定先于二进制 PCM 到达。
    func beginWriting() {
        startWriter()
    }

    var sampleRate: Double {
        return format.mSampleRate > 0 ? format.mSampleRate : 48000
    }

    private func startWriter() {
        writerQueue.async { [weak self] in
            guard let self else { return }
            while true {
                self.lock.lock()
                let alive = self.running
                var chunk = Data()
                if !self.pending.isEmpty {
                    chunk = self.pending
                    self.pending.removeAll(keepingCapacity: true)
                }
                self.lock.unlock()
                if !chunk.isEmpty {
                    FileHandle.standardOutput.write(chunk)
                }
                if !alive && chunk.isEmpty {
                    break
                }
                usleep(8_000)
            }
        }
    }

    private func handleInput(_ inputPointer: UnsafePointer<AudioBufferList>) {
        let buffers = UnsafeMutableAudioBufferListPointer(UnsafeMutablePointer(mutating: inputPointer))
        if buffers.isEmpty { return }
        var mono: [Float] = []
        if buffers.count >= 2 {
            let first = buffers[0]
            let second = buffers[1]
            guard let p0 = first.mData, let p1 = second.mData else { return }
            let n0 = Int(first.mDataByteSize) / MemoryLayout<Float>.size
            let n1 = Int(second.mDataByteSize) / MemoryLayout<Float>.size
            let frames = min(n0, n1)
            if frames <= 0 { return }
            let a = p0.assumingMemoryBound(to: Float.self)
            let b = p1.assumingMemoryBound(to: Float.self)
            mono.reserveCapacity(frames)
            for i in 0..<frames {
                mono.append((a[i] + b[i]) * 0.5)
            }
        } else {
            guard let p = buffers[0].mData else { return }
            let channels = max(1, Int(buffers[0].mNumberChannels))
            let total = Int(buffers[0].mDataByteSize) / MemoryLayout<Float>.size
            let frames = total / channels
            if frames <= 0 { return }
            let a = p.assumingMemoryBound(to: Float.self)
            mono.reserveCapacity(frames)
            if channels == 1 {
                for i in 0..<frames { mono.append(a[i]) }
            } else {
                let scale = 1.0 / Float(channels)
                for i in 0..<frames {
                    var sum: Float = 0
                    let base = i * channels
                    for c in 0..<channels { sum += a[base + c] }
                    mono.append(sum * scale)
                }
            }
        }
        guard !mono.isEmpty else { return }
        mono.withUnsafeBytes { raw in
            guard let base = raw.bindMemory(to: UInt8.self).baseAddress else { return }
            let data = Data(bytes: base, count: mono.count * MemoryLayout<Float>.size)
            lock.lock()
            pending.append(data)
            // 防止 stdout 阻塞导致后台内存无限增长
            if pending.count > 8 * 1024 * 1024 {
                let drop = pending.count - 4 * 1024 * 1024
                pending.removeFirst(drop - (drop % 4))
            }
            lock.unlock()
        }
    }

    func stop() {
        cleanup()
    }

    private func cleanup() {
        lock.lock()
        running = false
        lock.unlock()
        if aggregateID != AudioObjectID(kAudioObjectUnknown) {
            AudioDeviceStop(aggregateID, ioProcID)
            if let ioProcID {
                AudioDeviceDestroyIOProcID(aggregateID, ioProcID)
            }
            AudioHardwareDestroyAggregateDevice(aggregateID)
            aggregateID = AudioObjectID(kAudioObjectUnknown)
            ioProcID = nil
        }
        if tapID != AudioObjectID(kAudioObjectUnknown) {
            AudioHardwareDestroyProcessTap(tapID)
            tapID = AudioObjectID(kAudioObjectUnknown)
        }
        tapDescription = nil
    }
}

let args = Array(CommandLine.arguments.dropFirst())
if args.contains("--help") || args.contains("-h") {
    print("VoiceTraceAudioHelper --list | --capture --pids <pid,pid...>")
    exit(0)
}

if #available(macOS 14.2, *) {
    if args.contains("--list") {
        emitJSONLine("OK", ["apps": listApps()])
        exit(0)
    }
    if args.contains("--capture") {
        var pids: [Int32] = []
        if let idx = args.firstIndex(of: "--pids"), idx + 1 < args.count {
            for part in args[idx + 1].split(separator: ",") {
                if let p = Int32(part.trimmingCharacters(in: .whitespacesAndNewlines)), p > 0 {
                    pids.append(p)
                }
            }
        }
        if pids.isEmpty {
            fail("缺少要监听的进程编号（--pids）")
        }
        var objects: [AudioObjectID] = []
        for pid in pids {
            if let obj = translatePIDToProcessObject(pid) {
                objects.append(obj)
            }
        }
        if objects.isEmpty {
            fail("该应用尚未接入音频输出（请先播放声音后再选择监听），或应用不支持音频 Tap")
        }
        let capture = TapCapture()
        do {
            try capture.start(processIDs: objects)
            emitJSONLine("READY", ["sample_rate": capture.sampleRate, "channels": 1])
            fflush(stdout)
            capture.beginWriting()
        } catch {
            fail(error.localizedDescription)
        }
        signal(SIGINT, SIG_IGN)
        signal(SIGTERM, SIG_IGN)
        let sigInt = DispatchSource.makeSignalSource(signal: SIGINT, queue: .main)
        let sigTerm = DispatchSource.makeSignalSource(signal: SIGTERM, queue: .main)
        sigInt.setEventHandler {
            capture.stop()
            exit(0)
        }
        sigTerm.setEventHandler {
            capture.stop()
            exit(0)
        }
        sigInt.resume()
        sigTerm.resume()
        RunLoop.main.run()
    }
}

fail("不支持的参数：\(args.joined(separator: " "))")
