import sqlite3
import tempfile
import unittest
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from pathlib import Path
from threading import Barrier

from delegations import Delegations


class DelegationTests(unittest.TestCase):
    def setUp(self):
        directory = self.enterContext(tempfile.TemporaryDirectory())
        self.path = Path(directory) / 'delegations.sqlite'
        self.store = self.enterContext(closing(sqlite3.connect(self.path)))
        self.tasks = Delegations(self.store)

    def test_uncertain_submission_after_reconnect_is_not_retried(self):
        task, created = self.tasks.begin('thread-1', 'turn-1', '/work', 'read-only')
        self.assertTrue(created)
        self.assertIsNone(task.session_id)
        with closing(sqlite3.connect(self.path)) as db:
            reconnected = Delegations(db)
            self.assertEqual((task, False), reconnected.begin('thread-1', 'turn-1', '/work', 'read-only'))
            reconnected.bind('thread-1', task.task_id, 'session-1')
        record = self.tasks.get('thread-1', task.task_id)
        self.assertEqual('session-1', record.session_id)
        self.assertEqual((record, False), self.tasks.begin('thread-1', 'turn-1', '/work', 'read-only'))

    def test_unrelated_thread_and_session_rebinding_are_rejected(self):
        task, _ = self.tasks.begin('thread-1', 'turn-1', '/work', 'read-only')
        with self.assertRaises(LookupError):
            self.tasks.get('thread-2', task.task_id)
        with self.assertRaises(LookupError):
            self.tasks.bind('thread-2', task.task_id, 'session-1')
        self.tasks.bind('thread-1', task.task_id, 'session-1')
        self.tasks.bind('thread-1', task.task_id, 'session-1')
        with self.assertRaises(LookupError):
            self.tasks.bind('thread-1', task.task_id, 'session-2')
        other, _ = self.tasks.begin('thread-2', 'turn-1', '/work', 'read-only')
        with self.assertRaises(sqlite3.IntegrityError):
            self.tasks.bind('thread-2', other.task_id, 'session-1')
        self.assertIsNone(self.tasks.get('thread-2', other.task_id).session_id)

    def test_same_request_cannot_change_scope(self):
        self.tasks.begin('thread-1', 'turn-1', '/work', 'read-only')
        for cwd, preset in [('/other', 'read-only'), ('/work', 'workspace-write')]:
            with self.assertRaises(ValueError):
                self.tasks.begin('thread-1', 'turn-1', cwd, preset)

    def test_same_request_cannot_change_prompt(self):
        self.tasks.begin('thread-1', 'turn-1', '/work', 'read-only', 'original')
        with self.assertRaisesRegex(ValueError, 'cannot change delegation prompt'):
            self.tasks.begin('thread-1', 'turn-1', '/work', 'read-only', 'different')

    def test_retry_preserves_preset_after_default_changes(self):
        old, _ = self.tasks.begin('thread-1', 'turn-1', '/work', 'read-only')
        self.assertEqual((old, False), self.tasks.begin(
            'thread-1', 'turn-1', '/work', 'danger-full-access', preset_is_default=True,
        ))
        with self.assertRaisesRegex(ValueError, 'cannot change delegation scope'):
            self.tasks.begin('thread-1', 'turn-1', '/work', 'danger-full-access')

    def test_optional_native_target_survives_reconnect_and_repeated_handoffs(self):
        target = 'session-a'
        first, created = self.tasks.begin('one', 'request-1', '/work', 'native', 'prompt', target)
        self.assertTrue(created)
        self.assertTrue(first.attached)
        with closing(sqlite3.connect(self.path)) as db:
            store = Delegations(db)
            self.assertEqual((first, False), store.begin('one', 'request-1', '/work', 'native', 'prompt', target))
            second, _ = store.begin('two', 'request-2', '/work', 'native', 'prompt', target)
            self.assertNotEqual(first.task_id, second.task_id)
            self.assertEqual(target, second.session_id)
            with self.assertRaises(LookupError):
                store.get('two', first.task_id)
            for changed in (None, 'session-b'):
                with self.assertRaisesRegex(ValueError, 'target session'):
                    store.begin('one', 'request-1', '/work', 'native', 'prompt', changed)

    def test_only_one_concurrent_caller_gets_submit_permission(self):
        ready = Barrier(2, timeout=5)

        def begin():
            with closing(sqlite3.connect(self.path)) as db:
                store = Delegations(db)
                ready.wait()
                return store.begin('thread-1', 'turn-1', '/work', 'read-only')

        with ThreadPoolExecutor(max_workers=2) as pool:
            first, second = list(pool.map(lambda _: begin(), range(2)))
        self.assertEqual(first[0], second[0])
        self.assertEqual([False, True], sorted((first[1], second[1])))

    def test_review_selection_survives_reconnect_and_cannot_be_replaced(self):
        review = {'provider': 'test', 'model': 'exact', 'reasoningEffort': 'low'}
        task, _ = self.tasks.begin('thread', 'review-request', '/review', 'read-only', review=review)
        self.tasks.bind('thread', task.task_id, 'review-session')
        with closing(sqlite3.connect(self.path)) as db:
            store = Delegations(db)
            recovered = store.by_request('thread', 'review-request')
            self.assertEqual((review, 'review-session'), (recovered.review, recovered.session_id))
            with self.assertRaises(LookupError):
                store.by_request('other-thread', 'review-request')
            for replacement in (None, {**review, 'model': 'different'}):
                with self.assertRaisesRegex(ValueError, 'cannot change delegation scope'):
                    store.begin('thread', 'review-request', '/review', 'read-only', review=replacement)


if __name__ == '__main__':
    unittest.main()
