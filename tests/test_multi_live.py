"""Regressões do isolamento e da fila de transmissões simultâneas."""

import threading
import unittest
from unittest.mock import patch

from flask import Flask

from app.engines.live_engine import LiveEngine
from app.providers.base_provider import MediaContext
from app.routes import studio_routes


def context(handle: str, *, is_live: bool = True) -> MediaContext:
    return MediaContext(
        platform="kick", content_type="live" if is_live else "channel",
        media_id=handle, title=f"Live {handle}", channel_name=handle,
        channel_handle=handle, avatar_url="", stream_or_video_url=f"https://kick.com/{handle}",
        is_live=is_live, duration_seconds=0, chat_available=True, raw_metadata={"chatroom_id": 1},
    )


class FakeWorker:
    def __init__(self) -> None:
        self.started = False
        self.stopped = False
        self.chat_started = False
        self.reset = False
        self._on_finished = None

    def start_watching(self, stream):
        self.started = True
        self.stopped = False
        return True

    def stop_watching(self):
        self.stopped = True

    def start_chat(self, stream):
        self.chat_started = True

    def stop_chat(self):
        self.chat_started = False

    def reset_session(self):
        self.stopped = True
        self.chat_started = False
        self.reset = True

    def status(self):
        return {"active": self.started and not self.stopped, "cycles": 0, "clips_count": 0,
                "clips": [], "error": None, "live_transcript": [], "recent_messages": [],
                "spikes": [], "chat_warning": None}

    def finish(self):
        self._on_finished(self)


class MultiLiveTests(unittest.TestCase):
    def setUp(self):
        patcher = patch("app.engines.live_engine.LiveWatchWorker", FakeWorker)
        patcher.start()
        self.addCleanup(patcher.stop)
        self.engine = LiveEngine()
        self.update = patch.object(self.engine, "_update_channel_state")
        self.update.start()
        self.addCleanup(self.update.stop)
        for target in ("app.engines.live_engine.AIManager.is_enabled",
                       "app.engines.live_engine.ChatAnalyzer.is_enabled"):
            patcher = patch(target, return_value=True)
            patcher.start()
            self.addCleanup(patcher.stop)
        profile = patch.object(self.engine, "_worker_limit", return_value=2)
        profile.start()
        self.addCleanup(profile.stop)

    def test_streams_are_isolated_and_third_waits_for_a_worker(self):
        first, second, third = context("a"), context("b"), context("c")
        self.engine.add_or_focus_stream(first, 1)
        worker_a = self.engine.watch_worker
        self.engine.add_or_focus_stream(second, 2)
        worker_b = self.engine.watch_worker
        self.engine.add_or_focus_stream(third, 3)
        worker_c = self.engine.watch_worker
        self.assertTrue(worker_a.started and worker_b.started)
        self.assertFalse(worker_c.started)
        self.assertTrue(worker_c.chat_started)
        self.engine.focus_stream("kick:a")
        self.assertIs(self.engine.watch_worker, worker_a)
        self.assertFalse(worker_b.stopped)
        self.engine.remove_stream("kick:b")
        self.assertTrue(worker_b.reset)
        self.assertFalse(worker_c.started)
        worker_b.finish()
        self.assertTrue(worker_c.started)
        self.assertFalse(worker_a.stopped)
        self.assertEqual(self.engine.status()["focused_key"], "kick:a")

    def test_offline_clears_only_its_own_stream_and_fourth_is_rejected(self):
        for index, handle in enumerate(("a", "b", "c"), 1):
            self.engine.add_or_focus_stream(context(handle), index)
        with self.assertRaisesRegex(ValueError, "3"):
            self.engine.add_or_focus_stream(context("d"), 4)
        self.engine.add_or_focus_stream(context("b", is_live=False), 2)
        self.assertEqual({s["channel_key"] for s in self.engine.status()["active_streams"]},
                         {"kick:a", "kick:c"})
        self.assertEqual(self.engine.status()["focused_key"], "kick:c")

    def test_routes_focus_and_remove_only_the_requested_stream(self):
        self.engine.add_or_focus_stream(context("a"), 1)
        first = self.engine.watch_worker
        self.engine.add_or_focus_stream(context("b"), 2)
        second = self.engine.watch_worker
        app = Flask(__name__)
        app.register_blueprint(studio_routes.studio_bp)
        with patch.object(studio_routes, "_live_engine", self.engine):
            client = app.test_client()
            status = client.get("/api/studio/live-watch/status").json["data"]
            self.assertEqual([s["channel_key"] for s in status["active_streams"]], ["kick:a", "kick:b"])
            self.assertEqual(client.post("/api/studio/live-watch/streams/kick:a/focus").json["data"]["focused_key"],
                             "kick:a")
            self.assertEqual(client.delete("/api/studio/live-watch/streams/kick:b").status_code, 200)
            self.assertTrue(second.reset)
            self.assertFalse(first.reset)
            self.assertEqual(client.delete("/api/studio/live-watch/streams/kick:b").status_code, 404)


class RealWorkerQueueTests(unittest.TestCase):
    def test_queue_waits_until_previous_thread_really_exits(self):
        started = {name: threading.Event() for name in ("a", "b")}
        release = threading.Event()
        finished = threading.Event()
        def watch(worker, stream, stop):
            started[stream.channel_handle].set()
            stop.wait(3)
            if stream.channel_handle == "a":
                release.wait(3)
            else:
                finished.set()

        engine = LiveEngine()
        with patch.object(engine, "_update_channel_state"), \
                patch.object(engine, "_worker_limit", return_value=1), \
                patch("app.engines.live_engine.AIManager.is_enabled", return_value=True), \
                patch("app.services.live_watch_worker.AIManager.is_enabled", return_value=True), \
                patch("app.engines.live_engine.ChatAnalyzer.is_enabled", return_value=False), \
                patch("app.services.live_watch_worker.LiveWatchWorker._watch", watch):
            try:
                engine.add_or_focus_stream(context("a"), 1)
                self.assertTrue(started["a"].wait(1))
                engine.add_or_focus_stream(context("b"), 2)
                engine.remove_stream("kick:a")
                self.assertFalse(started["b"].wait(0.1))
                release.set()
                self.assertTrue(started["b"].wait(2))
            finally:
                release.set()
                if engine.get_stream_worker("kick:b"):
                    engine.remove_stream("kick:b")
                finished.wait(2)


if __name__ == "__main__":
    unittest.main()
