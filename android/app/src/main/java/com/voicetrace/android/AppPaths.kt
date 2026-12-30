package com.voicetrace.android

import android.content.Context
import java.io.File

object AppPaths {
    lateinit var modelsDir: File
        private set
    lateinit var clipsDir: File
        private set
    lateinit var uploadsDir: File
        private set
    lateinit var cacheDir: File
        private set

    fun init(ctx: Context) {
        val files = ctx.filesDir
        modelsDir = File(files, "models").apply { mkdirs() }
        clipsDir = File(files, "clips").apply { mkdirs() }
        uploadsDir = File(files, "uploads").apply { mkdirs() }
        cacheDir = File(ctx.cacheDir, "vt").apply { mkdirs() }
    }
}
