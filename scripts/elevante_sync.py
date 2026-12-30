#!/usr/bin/env python3
"""Fetch learner deadlines from Elevante (app.elevante.ai) for Deadline Dash.

Elevante is a separate LMS from IIMBx. Its learner API is a JSON API:
  * POST /api/auth/login                    -> {accessToken, user, ...}
  * GET  /api/auth/me                       -> current user (id, orgId, role)
  * GET  /api/organizations/{org}/courses   -> course catalogue with progress
  * GET  /api/organizations/{org}/courses/{course}/topics
  * GET  /api/organizations/{org}/topics/{topic}/content-blocks
  * GET  /api/organizations/{org}/courses/{course}/progress -> completedBlocks

Quiz/Assignment blocks carry their due date in `settings.dueDate` (or
`content.dueDate`); LiveSession blocks carry `content.scheduledDate` +
`scheduledTime` in IST. Only blocks that have a date are emitted as deadlines.
"""
import json
import os
import re
import sys
from datetime import datetime, timedelta, timezone

import requests

API = "https://app.elevante.ai/api"
APP = "https://app.elevante.ai"
UA = "deadline-dash-sync/1.0"
IST = timezone(timedelta(hours=5, minutes=30))
GRACE_SECONDS = 24 * 3600

# Short label shown in the row tag column. Falls back to "ELEV" for any
# Elevante course not listed here.
COURSE_TAGS = {
    "b597ab9c-22ac-47cf-bb40-a607274dab69": "GenAI",  # App Building with GenAI
}

TYPE_CATEGORY = {
    "Quiz": "cla",
    "Assignment": "assignment",
    "LiveSession": "liveSession",
}
TYPE_LABEL = {
    "Quiz": "Quiz",
    "Assignment": "Assignment",
    "LiveSession": "Live Session",
}


def configured() -> bool:
    return bool(
        os.environ.get("ELEVANTE_TOKEN")
        or (os.environ.get("ELEVANTE_EMAIL") and os.environ.get("ELEVANTE_PASSWORD"))
    )


def login(session: requests.Session, email: str, password: str) -> str:
    r = session.post(
        f"{API}/auth/login",
        json={"email": email.strip().lower(), "password": password},
        headers={"User-Agent": UA},
        timeout=30,
    )
    if r.status_code == 300:
        # Password is valid but the account belongs to several organisations;
        # the client then re-submits with orgId. Pick the first org.
        orgs = (r.json().get("detail") or {}).get("organizations") or []
        if not orgs:
            raise RuntimeError("Elevante login: multiple organisations, none listed")
        body = json.loads(r.request.body or b"{}")
        r = session.post(
            f"{API}/auth/login",
            json={**body, "orgId": orgs[0].get("id")},
            headers={"User-Agent": UA},
            timeout=30,
        )
    if r.status_code in (400, 401, 403):
        raise RuntimeError(f"Elevante login failed ({r.status_code}): check ELEVANTE_EMAIL / ELEVANTE_PASSWORD")
    r.raise_for_status()
    data = r.json()
    token = data.get("accessToken") or data.get("access_token") or data.get("token")
    if not token:
        raise RuntimeError("Elevante login: no access token in response")
    return token


def api_get(session: requests.Session, token: str, path: str, params: dict | None = None):
    r = session.get(
        f"{API}{path}",
        headers={"Authorization": f"Bearer {token}", "User-Agent": UA},
        params=params,
        timeout=60,
    )
    r.raise_for_status()
    return r.json()


def parse_dt(value: str | None) -> datetime | None:
    if not value:
        return None
    v = str(value).strip()
    if v.endswith("Z"):
        v = v[:-1] + "+00:00"
    try:
        dt = datetime.fromisoformat(v)
    except ValueError:
        return None
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt


def block_due_at(block: dict) -> datetime | None:
    """Due date of a Quiz/Assignment block (effective date wins over settings)."""
    content = block.get("content") or {}
    settings = block.get("settings") or {}
    return parse_dt(
        block.get("effectiveDueDate")
        or settings.get("dueDate")
        or content.get("dueDate")
    )


def live_start(block: dict) -> datetime | None:
    """Start of a LiveSession block; Elevante stores date + time in IST."""
    content = block.get("content") or {}
    date, time_ = content.get("scheduledDate"), content.get("scheduledTime")
    if not date or not time_:
        return None
    for fmt in ("%Y-%m-%d %H:%M", "%Y-%m-%d %H:%M:%S"):
        try:
            return datetime.strptime(f"{date} {time_}", fmt).replace(tzinfo=IST)
        except ValueError:
            continue
    return None


def normalize_block(
    block: dict,
    course: dict,
    completed: set[str],
    now_ts: float,
) -> dict | None:
    """Turn one Elevante content block into a Deadline Dash deadline, or None."""
    btype = block.get("type")
    category = TYPE_CATEGORY.get(btype)
    if category is None:
        return None
    if btype == "LiveSession":
        start = live_start(block)
    else:
        start = block_due_at(block)
    if start is None:
        return None
    if now_ts > start.timestamp() + GRACE_SECONDS:
        return None

    content = block.get("content") or {}
    block_id = block.get("id") or ""
    link = f"{APP}/courses/{course['id']}/content/{block_id}"
    if btype == "LiveSession" and content.get("meetingLink"):
        link = content["meetingLink"]

    return {
        "courseId": f"elevante:{course['id']}",
        "courseName": course["title"],
        "courseArchived": False,
        "courseTag": COURSE_TAGS.get(course["id"], "ELEV"),
        "title": (block.get("title") or "").strip() or TYPE_LABEL[btype],
        "assignmentType": TYPE_LABEL[btype],
        "category": category,
        "dueAt": start.isoformat(),
        "complete": block_id in completed,
        "learnerHasAccess": True,
        "link": link,
        "blockId": block_id,
    }


def fetch_courses(session: requests.Session, token: str, org_id: str) -> list[dict]:
    courses: list[dict] = []
    page = 1
    while True:
        data = api_get(
            session, token, f"/organizations/{org_id}/courses",
            params={"page": page, "limit": 100},
        )
        items = data.get("courses", []) if isinstance(data, dict) else data
        for c in items:
            if c.get("isPublished") is False:
                continue
            title = (c.get("title") or c.get("shortTitle") or "").strip()
            if not c.get("id") or not title:
                continue
            courses.append({"id": c["id"], "title": title})
        total_pages = (data.get("totalPages") if isinstance(data, dict) else None) or 1
        if page >= total_pages:
            break
        page += 1
    return courses


def _slug(text: str) -> str:
    return re.sub(r"[^a-z0-9]+", "-", text.lower()).strip("-") or "course"


def fetch_elevante_deadlines() -> tuple[list[dict], list[dict]]:
    """Return (courses, deadlines) ready to merge into public/deadlines.json."""
    session = requests.Session()
    email = os.environ.get("ELEVANTE_EMAIL", "").strip()
    password = os.environ.get("ELEVANTE_PASSWORD", "").strip()
    if email and password:
        # Password login is durable; the cached token is only a local fallback.
        token = login(session, email, password)
    else:
        token = os.environ.get("ELEVANTE_TOKEN", "").strip()
    if not token:
        raise RuntimeError("Elevante credentials missing (ELEVANTE_EMAIL/ELEVANTE_PASSWORD)")

    me = api_get(session, token, "/auth/me")
    org_id = me.get("orgId")
    if not org_id:
        raise RuntimeError("Elevante /auth/me returned no orgId")

    now_ts = datetime.now(timezone.utc).timestamp()
    courses_out: list[dict] = []
    deadlines: list[dict] = []

    for course in fetch_courses(session, token, org_id):
        topics = api_get(
            session, token,
            f"/organizations/{org_id}/courses/{course['id']}/topics",
        )
        if isinstance(topics, dict):
            topics = topics.get("topics") or topics.get("items") or []
        if not topics:
            continue

        completed: set[str] = set()
        try:
            progress = api_get(
                session, token,
                f"/organizations/{org_id}/courses/{course['id']}/progress",
            )
            completed = set(progress.get("completedBlocks") or [])
        except requests.RequestException as exc:
            print(f"  WARN: Elevante progress fetch failed for {course['id']}: {exc}",
                  file=sys.stderr)

        course_deadlines: list[dict] = []
        for topic in sorted(topics, key=lambda t: t.get("order") or 0):
            tid = topic.get("id")
            if not tid:
                continue
            blocks = api_get(
                session, token,
                f"/organizations/{org_id}/topics/{tid}/content-blocks",
            )
            if isinstance(blocks, dict):
                blocks = blocks.get("blocks") or blocks.get("items") or []
            for block in blocks:
                d = normalize_block(block, course, completed, now_ts)
                if d is not None:
                    course_deadlines.append(d)

        if course_deadlines:
            courses_out.append({
                "courseId": f"elevante:{course['id']}",
                "name": course["title"],
                "isArchived": False,
            })
            deadlines.extend(course_deadlines)

    deadlines.sort(key=lambda d: d["dueAt"])
    return courses_out, deadlines


def main() -> None:
    if not configured():
        raise SystemExit("set ELEVANTE_TOKEN or ELEVANTE_EMAIL + ELEVANTE_PASSWORD")
    courses, deadlines = fetch_elevante_deadlines()
    print(json.dumps({"courses": courses, "deadlines": deadlines}, indent=2))


if __name__ == "__main__":
    main()
