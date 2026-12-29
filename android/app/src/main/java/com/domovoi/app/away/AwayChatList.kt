package com.domovoi.app.away

import kotlinx.serialization.json.JsonNull
import kotlinx.serialization.json.JsonObject
import kotlinx.serialization.json.JsonPrimitive
import kotlinx.serialization.json.booleanOrNull
import kotlinx.serialization.json.longOrNull

/**
 * Whose chats a `chat.list` answer says these are: its `person_id` (1.6.0
 * houses; null when nobody is signed in on the phone there). An older house
 * leaves the field out, which changes nothing here ([Absent]).
 */
sealed interface AwayListPerson {
    /** The house doesn't say (an older one). */
    data object Absent : AwayListPerson

    /** `person_id: null`: nobody's. */
    data object Nobody : AwayListPerson

    data class Person(val id: Long) : AwayListPerson

    /** The pages of one read don't agree (the field on some and not others,
     *  or two values), or the value isn't a person id: the read can't be
     *  trusted to be one person's. */
    data object Mixed : AwayListPerson

    companion object {
        /** What one page says. */
        fun of(page: JsonObject): AwayListPerson {
            if (!page.containsKey("person_id")) return Absent
            return when (val v = page["person_id"]) {
                is JsonNull -> Nobody
                is JsonPrimitive -> v.longOrNull?.takeIf { !v.isString }?.let(::Person) ?: Mixed
                else -> Mixed
            }
        }

        /** What several pages (or the open and the archived list) say together:
         *  all the same, or [Mixed]. A field on only some pages is [Mixed]. */
        fun merge(a: AwayListPerson, b: AwayListPerson): AwayListPerson = if (a == b) a else Mixed
    }
}

/** A complete `chat.list` read: every page's threads, and whose they are. */
class AwayChatList(val threads: List<JsonObject>, val person: AwayListPerson) {
    override fun toString(): String = "AwayChatList(…)"
}

/** Joins the pages of one `chat.list` read: their threads, and whose they are
 *  (the pages must agree, [AwayListPerson.merge]). */
class AwayListPages {
    private val threads = mutableListOf<JsonObject>()
    private var person: AwayListPerson? = null

    fun add(page: JsonObject) {
        (page["threads"] as? kotlinx.serialization.json.JsonArray)?.forEach { (it as? JsonObject)?.let(threads::add) }
        val said = AwayListPerson.of(page)
        person = person?.let { AwayListPerson.merge(it, said) } ?: said
    }

    fun result(): AwayChatList = AwayChatList(threads.toList(), person ?: AwayListPerson.Absent)
}

/** A `chat.history` read of one chat, newest page first then older ones: its
 *  messages (oldest first) and whose they are (`person_id`, the same field as
 *  on `chat.list`; the pages must agree: [AwayListPerson.merge]). */
class AwayHistoryRead(val messages: List<JsonObject>, val person: AwayListPerson, val more: Boolean) {
    override fun toString(): String = "AwayHistoryRead(…)"
}

/** Joins the pages of one chat's `chat.history` reads. A page with the field
 *  next to one without it is [AwayListPerson.Mixed], like on the list. */
class AwayHistoryPages {
    private val messages = ArrayDeque<JsonObject>()
    private var person: AwayListPerson? = null
    private var more = false

    /** [page] is one `chat.history` answer; an older page goes before what is held. */
    fun add(page: JsonObject) {
        val said = AwayListPerson.of(page)
        person = person?.let { AwayListPerson.merge(it, said) } ?: said
        val got = (page["messages"] as? kotlinx.serialization.json.JsonArray).orEmpty().mapNotNull { it as? JsonObject }
        messages.addAll(0, got)
        more = (page["more"] as? JsonPrimitive)?.booleanOrNull == true
    }

    /** Whose the pages added so far say they are (absent before any). */
    fun person(): AwayListPerson = person ?: AwayListPerson.Absent

    fun result(): AwayHistoryRead = AwayHistoryRead(messages.toList(), person(), more)
}
