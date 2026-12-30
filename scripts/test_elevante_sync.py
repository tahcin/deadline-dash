#!/usr/bin/env python3
"""Unit tests for the Elevante deadline normalizer.

No network, no pytest, plain asserts.

Run:  python scripts/test_elevante_sync.py
"""
import sys
from datetime import datetime, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

import elevante_sync as es  # noqa: E402

COURSE = {"id": "b597ab9c-22ac-47cf-bb40-a607274dab69", "title": "App Building with GenAI"}
NOW = datetime(2026, 12, 30, 12, 0, tzinfo=timezone.utc).timestamp()


def test_quiz_due_date_and_category():
    block = {
        "id": "quiz-1",
        "type": "Quiz",
        "title": "What It Is and How It Works",
        "content": {"dueDate": "2026-12-30T17:00:00.000Z"},
        "settings": {"dueDate": "2026-12-30T17:00:00Z"},
    }
    d = es.normalize_block(block, COURSE, set(), NOW)
    assert d["category"] == "cla"
    assert d["assignmentType"] == "Quiz"
    assert d["title"] == "What It Is and How It Works"
    assert d["complete"] is False
    assert d["courseId"] == "elevante:" + COURSE["id"]
    assert d["courseTag"] == "GenAI"
    assert d["link"] == f"https://app.elevante.ai/courses/{COURSE['id']}/content/quiz-1"


def test_completed_blocks_marked():
    block = {
        "id": "asg-1",
        "type": "Assignment",
        "title": "Assignment 1 - Write and Test a Customer Chatbot",
        "settings": {"dueDate": "2026-12-30T17:00:00Z"},
    }
    d = es.normalize_block(block, COURSE, {"asg-1"}, NOW)
    assert d["category"] == "assignment"
    assert d["complete"] is True


def test_live_session_uses_ist_start_and_link():
    block = {
        "id": "live-1",
        "type": "LiveSession",
        "title": "Building a Workflow in n8n",
        "content": {
            "scheduledDate": "2027-01-11",
            "scheduledTime": "16:00",
            "meetingLink": "https://teams.microsoft.com/meet/123",
        },
    }
    d = es.normalize_block(block, COURSE, set(), NOW)
    assert d["category"] == "liveSession"
    assert d["dueAt"] == "2027-01-11T16:00:00+05:30"
    assert d["link"] == "https://teams.microsoft.com/meet/123"


def test_live_session_without_link_falls_back_to_course_page():
    block = {
        "id": "live-2",
        "type": "LiveSession",
        "title": "Planning, Designing and Building an App",
        "content": {"scheduledDate": "2027-01-18", "scheduledTime": "16:00"},
    }
    d = es.normalize_block(block, COURSE, set(), NOW)
    assert d["link"] == f"https://app.elevante.ai/courses/{COURSE['id']}/content/live-2"


def test_blocks_without_dates_or_irrelevant_are_skipped():
    assert es.normalize_block(
        {"id": "v1", "type": "Video", "title": "Intro"}, COURSE, set(), NOW
    ) is None
    assert es.normalize_block(
        {"id": "q1", "type": "Quiz", "title": "No due date", "content": {}, "settings": {}},
        COURSE, set(), NOW,
    ) is None
    old = {
        "id": "old-1",
        "type": "Quiz",
        "title": "Old quiz",
        "settings": {"dueDate": "2026-12-28T17:00:00Z"},
    }
    # More than the 24h grace period in the past.
    assert es.normalize_block(old, COURSE, set(), NOW) is None


def test_grace_period_keeps_recently_due_items():
    block = {
        "id": "recent-1",
        "type": "Quiz",
        "title": "Recent quiz",
        "settings": {"dueDate": "2026-12-29T17:00:00Z"},
    }
    d = es.normalize_block(block, COURSE, set(), NOW)
    assert d is not None and d["dueAt"] == "2026-12-29T17:00:00+00:00"


if __name__ == "__main__":
    tests = [v for k, v in sorted(globals().items()) if k.startswith("test_") and callable(v)]
    for t in tests:
        t()
        print(f"ok  {t.__name__}")
    print(f"{len(tests)} tests passed")
