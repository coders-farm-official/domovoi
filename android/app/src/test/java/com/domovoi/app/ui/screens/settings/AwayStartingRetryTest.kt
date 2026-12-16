package com.domovoi.app.ui.screens.settings

import com.domovoi.app.away.AwayText
import com.domovoi.app.away.EnrollResult
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Test

/** R8-DAC2-1, Security (c): a house that is still starting is "try again", offered, never a failure. */
class AwayStartingRetryTest {
    private val starting = EnrollResult.Refused(503, "starting", AwayText.HOUSE_STARTING_RETRY)

    @Test fun aStartingHouseOffersTryAgainInItsOwnWords() {
        assertTrue(enrollOffersRetry(starting))
        assertEquals("Your house is still starting. Try again in a minute.", enrollRetryBody(starting))
    }

    @Test fun anUnsafeSetupStillOffersItsOwnSentence() {
        val unsafe = EnrollResult.Refused(200, "keys_not_ours", AwayText.NOT_SAFE, retry = true)
        assertEquals(AwayText.NOT_SAFE, enrollRetryBody(unsafe))
    }

    @Test fun otherRefusalsOfferNothing() {
        assertFalse(enrollOffersRetry(EnrollResult.Refused(503, "identity_unavailable", AwayText.HOUSE_BUSY)))
        assertNull(enrollRetryBody(EnrollResult.Refused(200, null, AwayText.WRONG)))
    }

    @Test fun theCardSaysWhatItIsDoingWhileEnrolling() {
        assertEquals("Setting up a secure link to your house\u2026", awayEnrollingLine(true))
        assertEquals(AwayText.ENROLLING, awayEnrollingLine(true))
        assertNull(awayEnrollingLine(false))
    }
}
