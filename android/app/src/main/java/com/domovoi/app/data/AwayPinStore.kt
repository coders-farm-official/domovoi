package com.domovoi.app.data

import androidx.datastore.core.DataStore
import androidx.datastore.preferences.core.Preferences
import androidx.datastore.preferences.core.edit
import kotlinx.coroutines.CoroutineScope
import kotlinx.coroutines.ExperimentalCoroutinesApi
import kotlinx.coroutines.Job
import kotlinx.coroutines.SupervisorJob
import kotlinx.coroutines.flow.MutableStateFlow
import kotlinx.coroutines.launch
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.CoroutineDispatcher

/**
 * The DAC2 pin map ("1", or "1:<commitment>", per server) and how it reaches
 * disk (R8-ANDROID-REST-1). Each change is ONE DataStore edit that reads the
 * stored map, applies that one server's change to it and writes the result
 * back, on a single-file queue: two changes can't interleave or overwrite
 * each other with an older copy of the map, and a pin put in is never lost
 * to a slower, earlier write. The in-memory [flow] changes at once.
 */
class AwayPinStore @OptIn(ExperimentalCoroutinesApi::class) constructor(
    private val store: DataStore<Preferences>,
    private val key: Preferences.Key<String>,
    val flow: MutableStateFlow<Map<String, String>> = MutableStateFlow(emptyMap()),
    dispatcher: CoroutineDispatcher = Dispatchers.IO.limitedParallelism(1),
) {
    private val writer = CoroutineScope(SupervisorJob() + dispatcher)
    @Volatile private var newest: Job? = null

    /** Set (or, with null, clear) [server]'s pin; the returned job ends once it is on disk. */
    @Synchronized
    fun set(server: String, value: String?): Job {
        flow.value = ServerCredentials.withOwner(flow.value, server, value)
        val job = writer.launch {
            store.edit { p ->
                p[key] = ServerCredentials.encodeOwners(
                    ServerCredentials.withOwner(ServerCredentials.decodeOwners(p[key]), server, value),
                )
            }
        }
        newest = job
        return job
    }

    /** Returns once every change made so far is on disk. */
    suspend fun flush() {
        newest?.join()
    }
}
