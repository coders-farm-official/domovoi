package com.domovoi.app.away

import kotlinx.serialization.json.JsonNull
import kotlinx.serialization.json.JsonObject
import kotlinx.serialization.json.JsonPrimitive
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
