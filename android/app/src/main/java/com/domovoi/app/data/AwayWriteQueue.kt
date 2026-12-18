package com.domovoi.app.data

import kotlinx.coroutines.CoroutineDispatcher
import kotlinx.coroutines.CoroutineScope
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.ExperimentalCoroutinesApi
import kotlinx.coroutines.Job
import kotlinx.coroutines.SupervisorJob
import kotlinx.coroutines.launch
import kotlinx.coroutines.sync.Mutex
import kotlinx.coroutines.sync.withLock

/**
 * Away chat's settings state reaches disk in the order it was issued (the
 * same promise [AwayPinStore] makes for the pin; R8-ANDROID-FIXES-5). Every
 * write runs on one single-file queue, and each write job reads the state AS
 * IT IS when it runs, never a copy taken when it was issued: so two quick
 * changes can't land out of order, and the file always ends at the last one
 * issued.
 */
class AwayWriteQueue @OptIn(ExperimentalCoroutinesApi::class) constructor(
    dispatcher: CoroutineDispatcher = Dispatchers.IO.limitedParallelism(1),
) {
    private val writer = CoroutineScope(SupervisorJob() + dispatcher)
    @Volatile private var newest: Job? = null
    /** Fair: a write that suspends (a DataStore edit) holds the next one back. */
    private val turn = Mutex()

    /** Queue [write] (it reads the current state itself); the job ends once it ran. */
    @Synchronized
    fun submit(write: suspend () -> Unit): Job {
        val job = writer.launch { turn.withLock { write() } }
        newest = job
        return job
    }

    /** Returns once every write submitted so far has run. */
    suspend fun flush() {
        newest?.join()
    }
}
