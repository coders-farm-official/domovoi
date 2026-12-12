package com.domovoi.app.data

import androidx.datastore.preferences.core.PreferenceDataStoreFactory
import androidx.datastore.preferences.core.stringPreferencesKey
import androidx.datastore.preferences.core.Preferences
import androidx.datastore.core.DataStore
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

/** R8-ANDROID-REST-1: every pin change is one DataStore edit; none is lost or interleaved. */
class AwayPinStoreTest {
    @get:Rule val tmp = TemporaryFolder()
    private val key = stringPreferencesKey("away_pq_pins")

    private fun open(file: File): DataStore<Preferences> =
        PreferenceDataStoreFactory.create(scope = CoroutineScope(SupervisorJob() + Dispatchers.IO)) { file }

    @Test fun manyQuickChangesAllReachDisk() = runBlocking {
        val file = File(tmp.root, "d.preferences_pb")
        val ds = open(file)
        val store = AwayPinStore(ds, key)
        (0 until 60).map { i -> async(Dispatchers.Default) { store.set("http://h$i:6369", "1:c$i") } }.awaitAll()
        store.flush()
        val onDisk = ServerCredentials.decodeOwners(ds.data.first()[key])
        assertEquals(store.flow.value, onDisk)
        assertEquals(60, onDisk.size)
    }

    @Test fun aSetThenAClearOfOneServerEndsCleared() = runBlocking {
        val ds = open(File(tmp.root, "e.preferences_pb"))
        val store = AwayPinStore(ds, key)
        repeat(30) {
            store.set("http://a:6369", "1:x")
            store.set("http://a:6369", null)
            store.set("http://b:6369", "1")
        }
        store.flush()
        val onDisk = ServerCredentials.decodeOwners(ds.data.first()[key])
        assertEquals(store.flow.value, onDisk)
        assertEquals(setOf("http://b:6369"), onDisk.keys)
    }

    @Test fun anotherServersStoredPinSurvivesAWriteFromAStaleMemory() = runBlocking {
        val ds = open(File(tmp.root, "f.preferences_pb"))
        AwayPinStore(ds, key).also { it.set("http://old:6369", "1:o"); it.flush() }
        // A second store that never saw the first one's pin (memory behind the file).
        val late = AwayPinStore(ds, key)
        late.set("http://new:6369", "1")
        late.flush()
        assertEquals(setOf("http://old:6369", "http://new:6369"), ServerCredentials.decodeOwners(ds.data.first()[key]).keys)
    }
}
