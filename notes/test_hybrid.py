from io import BytesIO
from unittest.mock import patch

from django.contrib.auth import get_user_model
from django.test import TestCase, override_settings
from django.utils import timezone
from rest_framework.authtoken.models import Token

from notes.hybrid import (
    HybridSessionSimulator,
    SimulatedSection,
    StopSnapshot,
    UpgradeRequest,
    display_transcript,
    evaluate_upgrade,
    select_transcript_on_stop,
    stitch_sections,
    validate_microsoft_result,
)
from notes.hybrid_apply import apply_microsoft_upgrade, remember_deleted_note
from notes.models import Note, TranscriptionSection

User = get_user_model()

APPLE = "I walked to the shop and bought milk."
MICROSOFT = "I walked to the shop and bought milk for tea."
LONG_APPLE = " ".join(["walking"] * 24)
LONG_MICROSOFT = " ".join(["walking"] * 26)


class HybridPolicyTests(TestCase):
    def test_stitches_overlapping_sections_in_index_order(self):
        result = stitch_sections(
            [
                {"index": 1, "text": "to the shop and bought milk"},
                {"index": 0, "text": "I walked to the shop and"},
            ],
            expected_count=2,
        )
        self.assertTrue(result["reliable"])
        self.assertEqual(result["text"], "I walked to the shop and bought milk")

    def test_timestamp_alignment_drops_overlap_words(self):
        result = stitch_sections(
            [
                {
                    "index": 0,
                    "text": "hello there friend",
                    "start_seconds": 0,
                    "end_seconds": 15,
                    "words": [
                        {"word": "hello", "start": 0.1},
                        {"word": "there", "start": 0.6},
                        {"word": "friend", "start": 14.2},
                    ],
                },
                {
                    "index": 1,
                    "text": "friend again later",
                    "start_seconds": 13,
                    "end_seconds": 22,
                    "words": [
                        {"word": "friend", "start": 1.2},
                        {"word": "again", "start": 3.0},
                        {"word": "later", "start": 4.0},
                    ],
                },
            ],
            expected_count=2,
        )
        self.assertTrue(result["reliable"])
        self.assertEqual(result["text"], "hello there friend again later")

    def test_missing_and_duplicated_sections_are_unreliable(self):
        missing = stitch_sections([{"index": 0, "text": "hello"}], expected_count=2)
        self.assertFalse(missing["reliable"])
        duplicated = stitch_sections(
            [{"index": 0, "text": "hello"}, {"index": 0, "text": "hello again"}],
            expected_count=1,
        )
        self.assertFalse(duplicated["reliable"])

    def test_unaligned_overlap_is_unreliable(self):
        result = stitch_sections(
            [
                {"index": 0, "text": "alpha bravo charlie delta echo foxtrot"},
                {"index": 1, "text": "golf hotel india juliet kilo lima"},
            ],
            expected_count=2,
        )
        self.assertFalse(result["reliable"])

    def test_display_priority_prefers_user_edits(self):
        text = display_transcript(
            edited_text="User version",
            edited_at=timezone.now(),
            mai_tidied_text="Microsoft tidy",
            mai_transcript="Microsoft raw",
            apple_speech_transcript="Apple raw",
        )
        self.assertEqual(text, "User version")

    def test_empty_and_truncated_microsoft_are_rejected(self):
        self.assertFalse(validate_microsoft_result("", duration=12)["ok"])
        verdict = validate_microsoft_result("Hi", duration=30, apple_text=LONG_APPLE)
        self.assertFalse(verdict["ok"])
        self.assertEqual(verdict["reason"], "truncated")


class HybridStopSelectionTests(TestCase):
    def test_microsoft_ready_immediately_does_not_wait(self):
        session = HybridSessionSimulator(
            duration=12,
            apple_text=APPLE,
            microsoft_full_text=MICROSOFT,
            microsoft_complete_at_ms=0,
        )
        decision = session.press_stop()
        self.assertEqual(decision.scenario, "A")
        self.assertEqual(session.source, "microsoft")
        self.assertEqual(session.metrics.stop_to_first_transcript_ms, 0)
        self.assertFalse(session.provisional)
        self.assertTrue(session.audio_retained)

    def test_microsoft_ready_in_800_ms_uses_microsoft(self):
        session = HybridSessionSimulator(
            duration=12,
            apple_text=APPLE,
            microsoft_full_text=MICROSOFT,
            microsoft_complete_at_ms=800,
        )
        decision = session.press_stop()
        self.assertEqual(decision.scenario, "A")
        self.assertEqual(session.metrics.stop_to_first_transcript_ms, 800)
        self.assertEqual(session.displayed, MICROSOFT)

    def test_microsoft_ready_in_1500_ms_uses_microsoft(self):
        session = HybridSessionSimulator(
            duration=12,
            apple_text=APPLE,
            microsoft_full_text=MICROSOFT,
            microsoft_complete_at_ms=1500,
        )
        decision = session.press_stop()
        self.assertEqual(decision.scenario, "A")
        self.assertEqual(session.displayed, MICROSOFT)
        self.assertEqual(session.metrics.stop_to_first_transcript_ms, 1500)

    def test_microsoft_ready_in_3500_ms_falls_back_to_apple(self):
        session = HybridSessionSimulator(
            duration=12,
            apple_text=APPLE,
            apple_complete_at_ms=0,
            microsoft_full_text=MICROSOFT,
            microsoft_complete_at_ms=3500,
        )
        decision = session.press_stop()
        self.assertEqual(decision.scenario, "B")
        self.assertEqual(session.displayed, APPLE)
        self.assertTrue(session.provisional)
        self.assertEqual(session.metrics.stop_to_first_transcript_ms, 1500)
        self.assertEqual(session.status, "provisional_transcript")
        upgraded = session.finish_microsoft(3500)
        self.assertTrue(upgraded["applied"])
        self.assertEqual(session.source, "microsoft")
        self.assertTrue(session.metrics.upgraded)
        self.assertTrue(session.audio_retained)

    def test_microsoft_ready_after_10_seconds_upgrades_later(self):
        session = HybridSessionSimulator(
            duration=18,
            apple_text=LONG_APPLE,
            microsoft_full_text=LONG_MICROSOFT,
            microsoft_complete_at_ms=10_000,
        )
        session.press_stop()
        self.assertEqual(session.source, "apple")
        result = session.finish_microsoft(10_000)
        self.assertTrue(result["applied"])
        self.assertEqual(session.displayed, LONG_MICROSOFT)

    def test_microsoft_timeout_keeps_apple_and_audio(self):
        session = HybridSessionSimulator(
            duration=12,
            apple_text=APPLE,
            microsoft_full_text=MICROSOFT,
            microsoft_timeout=True,
        )
        session.press_stop()
        self.assertEqual(session.source, "apple")
        result = session.finish_microsoft(30_000)
        self.assertFalse(result["applied"])
        self.assertEqual(session.displayed, APPLE)
        self.assertTrue(session.audio_retained)

    def test_offline_uses_apple_immediately(self):
        session = HybridSessionSimulator(
            duration=12,
            apple_text=APPLE,
            microsoft_full_text=MICROSOFT,
            online_at_stop=False,
        )
        decision = session.press_stop()
        self.assertEqual(decision.scenario, "C")
        self.assertEqual(decision.status_label, "Saved on device")
        self.assertEqual(session.metrics.stop_to_first_transcript_ms, 0)
        self.assertTrue(session.audio_retained)

    def test_reconnect_after_stop_can_upgrade(self):
        session = HybridSessionSimulator(
            duration=12,
            apple_text=APPLE,
            microsoft_full_text=MICROSOFT,
            online_at_stop=False,
            reconnect_after_stop_ms=4000,
            microsoft_complete_at_ms=4500,
        )
        session.press_stop()
        self.assertEqual(session.source, "apple")
        result = session.finish_microsoft(4500)
        self.assertTrue(result["applied"])
        self.assertEqual(session.source, "microsoft")

    def test_reconnect_before_stop_can_use_microsoft(self):
        session = HybridSessionSimulator(
            duration=20,
            apple_text=LONG_APPLE,
            microsoft_full_text=LONG_MICROSOFT,
            online_at_stop=False,
            reconnect_before_stop=True,
            microsoft_complete_at_ms=0,
        )
        decision = session.press_stop()
        self.assertEqual(decision.scenario, "A")

    def test_disconnect_halfway_queues_remaining_sections(self):
        session = HybridSessionSimulator(
            duration=32,
            apple_text=LONG_APPLE,
            microsoft_full_text=LONG_MICROSOFT,
            microsoft_sections=[
                SimulatedSection(0, " ".join(["walking"] * 20), 200),
                SimulatedSection(1, " ".join(["walking"] * 20), 9_000, upload_ok=False),
            ],
            online_during_recording=True,
            online_at_stop=False,
        )
        session.press_stop()
        self.assertEqual(session.source, "apple")
        self.assertGreaterEqual(session.metrics.outstanding_sections_at_stop, 1)
        self.assertTrue(session.audio_retained)

    def test_apple_unavailable_waits_or_pends(self):
        session = HybridSessionSimulator(
            duration=12,
            apple_text="",
            apple_available=False,
            microsoft_full_text=MICROSOFT,
            microsoft_complete_at_ms=3500,
        )
        decision = session.press_stop()
        self.assertEqual(decision.scenario, "D")
        self.assertEqual(session.displayed, "")
        result = session.finish_microsoft(3500)
        self.assertTrue(result["applied"])
        self.assertEqual(session.displayed, MICROSOFT)
        self.assertTrue(session.audio_retained)

    def test_empty_apple_transcript_is_pending_until_microsoft(self):
        session = HybridSessionSimulator(
            duration=12,
            apple_text="",
            apple_available=True,
            microsoft_full_text=MICROSOFT,
            microsoft_complete_at_ms=3500,
        )
        decision = session.press_stop()
        self.assertIn(decision.scenario, {"D", "B"})
        self.assertTrue(session.audio_retained)

    def test_empty_microsoft_preserves_apple(self):
        session = HybridSessionSimulator(
            duration=12,
            apple_text=APPLE,
            microsoft_full_text="",
            microsoft_complete_at_ms=1600,
        )
        session.press_stop()
        result = session.finish_microsoft(1600)
        self.assertFalse(result["applied"])
        self.assertEqual(session.displayed, APPLE)
        self.assertTrue(session.audio_retained)

    def test_truncated_microsoft_preserves_apple(self):
        session = HybridSessionSimulator(
            duration=30,
            apple_text=LONG_APPLE,
            microsoft_full_text="Hi",
            microsoft_complete_at_ms=2000,
        )
        session.press_stop()
        result = session.finish_microsoft(2000)
        self.assertFalse(result["applied"])
        self.assertEqual(session.displayed, LONG_APPLE)
        self.assertGreaterEqual(session.metrics.rejected_upgrades, 1)

    def test_out_of_order_sections_still_combine(self):
        session = HybridSessionSimulator(
            duration=32,
            apple_text=LONG_APPLE,
            microsoft_full_text="I walked to the shop and bought milk today",
            microsoft_sections=[
                SimulatedSection(
                    1,
                    "and then I kept walking past the shop and bought milk today after lunch",
                    100,
                    start_seconds=13,
                    end_seconds=32,
                ),
                SimulatedSection(
                    0,
                    "I walked along the river and then I kept walking past the shop and",
                    400,
                    start_seconds=0,
                    end_seconds=15,
                ),
            ],
            microsoft_complete_at_ms=400,
        )
        decision = session.press_stop()
        self.assertEqual(decision.scenario, "A")
        self.assertIn("bought milk today", session.raw_microsoft)

    def test_user_edit_is_never_overwritten(self):
        session = HybridSessionSimulator(
            duration=12,
            apple_text=APPLE,
            microsoft_full_text=MICROSOFT,
            microsoft_complete_at_ms=3500,
        )
        session.press_stop()
        session.edit("My own wording.")
        result = session.finish_microsoft(3500)
        self.assertFalse(result["applied"])
        self.assertEqual(result["reason"], "user_edited")
        self.assertEqual(session.displayed, "My own wording.")

    def test_viewing_defers_visible_upgrade(self):
        session = HybridSessionSimulator(
            duration=12,
            apple_text=APPLE,
            microsoft_full_text=MICROSOFT,
            microsoft_complete_at_ms=3500,
        )
        session.press_stop()
        session.viewing = True
        result = session.finish_microsoft(3500)
        self.assertEqual(result["reason"], "deferred_visible")
        self.assertEqual(session.displayed, APPLE)
        session.leave_screen()
        self.assertEqual(session.displayed, MICROSOFT)

    def test_delete_blocks_late_microsoft(self):
        session = HybridSessionSimulator(
            duration=12,
            apple_text=APPLE,
            microsoft_full_text=MICROSOFT,
            microsoft_complete_at_ms=3500,
        )
        session.press_stop()
        session.delete()
        result = session.finish_microsoft(3500)
        self.assertEqual(result["reason"], "deleted")
        self.assertTrue(session.microsoft_cancelled)
        self.assertEqual(session.displayed, "")

    def test_tidy_failure_keeps_raw_microsoft(self):
        session = HybridSessionSimulator(
            duration=12,
            apple_text=APPLE,
            microsoft_full_text=MICROSOFT,
            microsoft_complete_at_ms=0,
            tidy_ok=False,
        )
        session.press_stop()
        self.assertEqual(session.displayed, MICROSOFT)
        self.assertEqual(session.tidied, "")
        self.assertTrue(session.audio_retained)

    def test_backend_failure_keeps_audio_and_apple(self):
        session = HybridSessionSimulator(
            duration=12,
            apple_text=APPLE,
            microsoft_full_text=MICROSOFT,
            backend_ok=False,
        )
        session.press_stop()
        self.assertEqual(session.source, "apple")
        result = session.finish_microsoft(2000)
        self.assertFalse(result["applied"])
        self.assertTrue(session.audio_retained)

    def test_neither_ready_saves_pending(self):
        decision = select_transcript_on_stop(
            StopSnapshot(
                elapsed_ms=3000,
                online=True,
                microsoft_complete=False,
                apple_text="",
                apple_available=False,
                duration=9,
            )
        )
        self.assertEqual(decision.scenario, "D")
        self.assertEqual(decision.processing_status, "transcription_pending")

    def test_threshold_is_selection_deadline_not_request_timeout(self):
        waiting = select_transcript_on_stop(
            StopSnapshot(elapsed_ms=200, online=True, microsoft_complete=False, duration=9)
        )
        self.assertTrue(waiting.wait_for_microsoft)
        self.assertTrue(waiting.keep_microsoft_running)


class HybridPersistenceTests(TestCase):
    def setUp(self):
        self.user = User.objects.create_user("hybrid@example.com", "password12")
        self.token = Token.objects.create(user=self.user)

    def test_web_edit_blocks_upgrade(self):
        note = Note.objects.create(
            user=self.user,
            duration=12,
            apple_speech_transcript=APPLE,
            transcript_source="apple",
            is_provisional=True,
            gpt_tidied_text=APPLE,
            did_gpt_transcribe_tidy=True,
        )
        self.client.force_login(self.user)
        response = self.client.post(f"/notes/{note.id}/edit/", {"text": "Edited on the web."})
        self.assertEqual(response.status_code, 302)
        note.refresh_from_db()
        result = apply_microsoft_upgrade(note, MICROSOFT)
        self.assertFalse(result["applied"])
        note.refresh_from_db()
        self.assertEqual(note.display_text, "Edited on the web.")
        self.assertEqual(note.edited_text, "Edited on the web.")

    def test_deleted_note_cannot_be_recreated_by_late_sync(self):
        note = Note.objects.create(user=self.user, duration=8, apple_speech_transcript=APPLE)
        note_id = note.id
        remember_deleted_note(self.user, note_id)
        note.delete()
        response = self.client.put(
            f"/api/notes/{note_id}/",
            {"id": str(note_id), "duration": 8, "apple_speech_transcript": APPLE},
            content_type="application/json",
            HTTP_AUTHORIZATION=f"Token {self.token.key}",
        )
        self.assertEqual(response.status_code, 410)
        self.assertFalse(Note.objects.filter(id=note_id).exists())

    @override_settings(OPENROUTER_API_KEY="openrouter-test")
    @patch(
        "notes.api.transcribe_openrouter",
        return_value={
            "text": "I walked to the shop and",
            "model": "microsoft/mai-transcribe-2.5",
            "label": "MAI-Transcribe 2.5",
            "latency_ms": 120,
            "words": [],
        },
    )
    def test_section_upload_is_idempotent(self, transcribe):
        recording_id = "aaaaaaaa-aaaa-aaaa-aaaa-aaaaaaaaaaaa"
        audio = BytesIO(b"fake-audio")
        audio.name = "section.wav"
        payload = {
            "audio": audio,
            "recording_id": recording_id,
            "section_index": "0",
            "start_ms": "0",
            "end_ms": "15000",
            "overlap_ms": "2000",
            "idempotency_key": f"{recording_id}:0:0",
            "expected_section_count": "1",
        }
        first = self.client.post(
            "/api/transcription/mai/section/",
            payload,
            HTTP_AUTHORIZATION=f"Token {self.token.key}",
        )
        self.assertEqual(first.status_code, 200)
        audio2 = BytesIO(b"fake-audio")
        audio2.name = "section.wav"
        payload["audio"] = audio2
        second = self.client.post(
            "/api/transcription/mai/section/",
            payload,
            HTTP_AUTHORIZATION=f"Token {self.token.key}",
        )
        self.assertEqual(second.status_code, 200)
        self.assertTrue(second.json()["cached"])
        self.assertEqual(transcribe.call_count, 1)
        self.assertEqual(TranscriptionSection.objects.filter(recording_id=recording_id).count(), 1)

    @patch("notes.api.transcribe_openrouter", return_value={"text": "First section"})
    def test_live_section_saved_without_publishing_partial_note(self, transcribe):
        note = Note.objects.create(user=self.user, duration=32)
        audio = BytesIO(b"fake-audio")
        audio.name = "section.wav"
        response = self.client.post(
            "/api/transcription/mai/section/",
            {"audio": audio, "recording_id": str(note.id), "section_index": "0", "end_ms": "15000"},
            HTTP_AUTHORIZATION=f"Token {self.token.key}",
        )
        self.assertEqual(response.status_code, 200)
        section = TranscriptionSection.objects.get(recording_id=note.id)
        self.assertEqual(section.transcript_text, "First section")
        note.refresh_from_db()
        self.assertFalse(note.mai_transcript)

    def test_multiple_pending_notes_stay_distinct(self):
        first = Note.objects.create(user=self.user, duration=9, processing_status="transcription_pending")
        second = Note.objects.create(user=self.user, duration=11, processing_status="awaiting_connection")
        self.assertNotEqual(first.id, second.id)
        self.assertEqual(Note.objects.filter(user=self.user).count(), 2)

    def test_upgrade_revision_increments(self):
        note = Note.objects.create(
            user=self.user,
            duration=12,
            apple_speech_transcript=APPLE,
            gpt_tidied_text=APPLE,
            transcript_source="apple",
            is_provisional=True,
            transcript_revision=1,
        )
        result = apply_microsoft_upgrade(note, MICROSOFT)
        self.assertTrue(result["applied"])
        note.refresh_from_db()
        self.assertEqual(note.transcript_source, "microsoft")
        self.assertGreater(note.transcript_revision, 1)
        self.assertFalse(note.is_provisional)
        self.assertEqual(note.mai_transcript, MICROSOFT)
