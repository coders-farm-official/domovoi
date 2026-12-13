package com.domovoi.app.data

import androidx.datastore.core.DataStore
import androidx.datastore.preferences.core.PreferenceDataStoreFactory
import androidx.datastore.preferences.core.Preferences
import androidx.datastore.preferences.core.edit
import androidx.datastore.preferences.core.stringPreferencesKey
import kotlinx.coroutines.CoroutineScope
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.SupervisorJob
import kotlinx.coroutines.async
import kotlinx.coroutines.awaitAll
import kotlinx.coroutines.flow.first
import kotlinx.coroutines.runBlocking
import org.junit.Assert.assertEquals
import org.junit.Rule
import org.junit.Test
import org.junit.rules.TemporaryFolder
import java.io.File
import java.util.concurrent.atomic.AtomicInteger

/** R8-ANDROID-FIXES-5: away state in Settings is written in issue order, like the pin. */
class AwayWriteQueueTest {
    @get:Rule val tmp = TemporaryFolder()
    private val key = stringPreferencesKey("away_notes")

    private fun open(name: String): DataStore<Preferences> =
        PreferenceDataStoreFactory.create(scope = CoroutineScope(SupervisorJob() + Dispatchers.IO)) { File(tmp.root, name) }

    /** Exactly the shape of Prefs' setters: change memory under a lock, queue a write that reads memory when it runs. */
    private class State(val ds: DataStore<Preferences>, val key: Preferences.Key<String>, val queue: AwayWriteQueue) {
        @Volatile var value: Map<String, String> = emptyMap()
        @Synchronized fun set(server: String, line: String?) {
            value = ServerCredentials.withOwner(value, server, line)
            queue.submit { ds.edit { it[key] = ServerCredentials.encodeOwners(value) } }
        }
    }

    @Test fun manyConcurrentWritesEndInTheLastIssuedState() = runBlocking {
        val ds = open("a.preferences_pb")
        val st = State(ds, key, AwayWriteQueue())
        (0 until 200).map { i -> async(Dispatchers.Default) { st.set("http://h${i % 7}:6369", "line $i") } }.awaitAll()
        st.queue.flush()
        assertEquals(st.value, ServerCredentials.decodeOwners(ds.data.first()[key]))
    }

    @Test fun aSetThenAClearEndsCleared() = runBlocking {
        val ds = open("b.preferences_pb")
        val st = State(ds, key, AwayWriteQueue())
        repeat(100) {
            st.set("http://a:6369", "needs setting up")
            st.set("http://a:6369", null)
        }
        st.queue.flush()
        assertEquals(emptyMap<String, String>(), ServerCredentials.decodeOwners(ds.data.first()[key]))
    }

    @Test fun writesRunOneAtATimeInTheOrderIssued() = runBlocking {
        val q = AwayWriteQueue()
        val running = AtomicInteger()
        var overlapped = false
        val order = java.util.Collections.synchronizedList(mutableListOf<Int>())
        repeat(50) { i ->
            q.submit {
                if (running.incrementAndGet() > 1) overlapped = true
                if (i % 5 == 0) kotlinx.coroutines.delay(2)
                order += i
                running.decrementAndGet()
            }
        }
        q.flush()
        assertEquals((0 until 50).toList(), order.toList())
        assertEquals(false, overlapped)
    }
}
