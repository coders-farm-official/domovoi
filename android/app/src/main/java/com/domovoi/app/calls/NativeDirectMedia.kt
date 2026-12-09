package com.domovoi.app.calls

/**
 * Where native/domovoi-calls (UDX + secret-stream + libopus, behind its C
 * API and JNI shim) plugs into the app: the ONLY file that may name it.
 *
 * To wire it in:
 * 1. Build the library for the app's ABIs and package it (as the app's
 *    other native libraries are; android/README.md lists them).
 * 2. Implement [DirectMediaProvider], [DirectAttempt], [DirectLink] and
 *    [CallCodec] over the JNI functions in a class here.
 * 3. Return it from [load] and set [ENABLED] to true. [DirectCallMedia]
 *    then reports `available`, and away calling shows wherever the house
 *    also says it can carry calls ([AwayCallGate]).
 *
 * Until then [load] returns null: away calling stays hidden.
 */
internal object NativeDirectMedia {
    /** The gate: false until the native library is in the app. */
    const val ENABLED = false

    fun load(): DirectMediaProvider? {
        if (!ENABLED) return null
        return null
    }
}
