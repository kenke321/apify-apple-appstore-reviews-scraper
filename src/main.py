from __future__ import annotations

import asyncio
import re
from typing import Any

import httpx
from apify import Actor

HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) "
        "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
    ),
    "Accept": "application/json, text/plain, */*",
}

APP_ID_RE = re.compile(r"(?:id)?(\d{6,12})")


def extract_app_id(raw: str) -> str | None:
    m = APP_ID_RE.search(raw.strip())
    return m.group(1) if m else None


async def safe_charge(event_name: str, count: int) -> None:
    if count <= 0:
        return
    try:
        if hasattr(Actor, "charge"):
            await Actor.charge(event_name=event_name, count=count)
    except Exception as exc:
        Actor.log.debug(f"PPE charge skipped/local mode ({event_name} x{count}): {exc}")


async def lookup_app(client: httpx.AsyncClient, app_id: str, country: str) -> dict[str, Any]:
    try:
        resp = await client.get(
            "https://itunes.apple.com/lookup",
            params={"id": app_id, "country": country},
            timeout=15.0,
        )
        results = resp.json().get("results") or []
        return results[0] if results else {}
    except Exception:
        return {}


async def search_apps(
    client: httpx.AsyncClient,
    keyword: str,
    country: str,
    limit: int = 3,
) -> list[dict[str, Any]]:
    try:
        resp = await client.get(
            "https://itunes.apple.com/search",
            params={"term": keyword, "country": country, "entity": "software", "limit": limit},
            timeout=15.0,
        )
        return resp.json().get("results") or []
    except Exception:
        return []


async def fetch_app_reviews(
    client: httpx.AsyncClient,
    app_id: str,
    app_meta: dict[str, Any],
    country: str,
    max_reviews: int,
    max_rating: int,
) -> list[dict[str, Any]]:
    collected: list[dict[str, Any]] = []
    app_name = str(app_meta.get("trackName") or f"App {app_id}")
    developer = str(app_meta.get("sellerName") or app_meta.get("artistName") or "")
    avg_rating = app_meta.get("averageUserRating")
    bundle_id = str(app_meta.get("bundleId") or "")

    for page in range(1, 11):
        if len(collected) >= max_reviews:
            break
        url = (
            f"https://itunes.apple.com/{country}/rss/customerreviews/"
            f"page={page}/id={app_id}/sortby=mostrecent/json"
        )
        try:
            resp = await client.get(url, timeout=20.0)
            if resp.status_code != 200:
                break
            feed = resp.json().get("feed") or {}
        except Exception as exc:
            Actor.log.warning(f"Reviews page {page} failed for {app_id}: {exc}")
            break

        entries = feed.get("entry") or []
        if isinstance(entries, dict):
            entries = [entries]
        if not entries:
            break

        page_added = 0
        for e in entries:
            if not isinstance(e, dict) or "im:rating" not in e:
                continue
            rating = int((e.get("im:rating") or {}).get("label") or 0)
            if rating > max_rating:
                continue
            review_id = str((e.get("id") or {}).get("label") or "")
            title = str((e.get("title") or {}).get("label") or "").strip()
            content = str((e.get("content") or {}).get("label") or "").strip()
            author = str(((e.get("author") or {}).get("name") or {}).get("label") or "")
            version = str((e.get("im:version") or {}).get("label") or "")
            updated = str((e.get("updated") or {}).get("label") or "")
            vote_sum = int((e.get("im:voteSum") or {}).get("label") or 0)

            item = {
                "reviewId": review_id,
                "appId": app_id,
                "appName": app_name,
                "bundleId": bundle_id,
                "developer": developer,
                "appAverageRating": avg_rating,
                "country": country,
                "rating": rating,
                "title": title,
                "content": content,
                "author": author,
                "appVersion": version,
                "helpfulVotes": vote_sum,
                "updatedAt": updated,
                "appStoreUrl": f"https://apps.apple.com/{country}/app/id{app_id}",
                "markdown": f"### [{rating}★] {title} ({app_name} v{version})\n{content}",
            }
            collected.append(item)
            page_added += 1
            if len(collected) >= max_reviews:
                break

        if page_added == 0 and len(entries) < 10:
            break
        await asyncio.sleep(0.25)

    return collected[:max_reviews]


async def main() -> None:
    async with Actor:
        actor_input = await Actor.get_input() or {}

        raw_ids = [
            str(x).strip() for x in (actor_input.get("appIdsOrUrls") or []) if str(x).strip()
        ]
        keywords = [
            str(x).strip() for x in (actor_input.get("searchKeywords") or []) if str(x).strip()
        ]
        country = str(actor_input.get("country") or "us").lower()[:2]
        max_reviews = max(1, min(500, int(actor_input.get("maxReviewsPerApp") or 25)))
        max_rating = max(1, min(5, int(actor_input.get("maxRatingFilter") or 5)))

        if not raw_ids and not keywords:
            raw_ids = ["6448311069"]

        total_pushed = 0
        seen_apps: set[str] = set()

        async with httpx.AsyncClient(headers=HEADERS, follow_redirects=True) as client:
            app_targets: list[tuple[str, dict[str, Any]]] = []

            for raw in raw_ids:
                aid = extract_app_id(raw)
                if aid and aid not in seen_apps:
                    seen_apps.add(aid)
                    meta = await lookup_app(client, aid, country)
                    app_targets.append((aid, meta))

            for kw in keywords:
                Actor.log.info(f"Searching App Store for: {kw}")
                found = await search_apps(client, kw, country, limit=3)
                for app in found:
                    aid = str(app.get("trackId") or "")
                    if aid and aid not in seen_apps:
                        seen_apps.add(aid)
                        app_targets.append((aid, app))

            for aid, meta in app_targets:
                Actor.log.info(
                    f"Extracting up to {max_reviews} reviews for {meta.get('trackName') or aid} ({country})"
                )
                reviews = await fetch_app_reviews(
                    client, aid, meta, country, max_reviews, max_rating
                )
                if reviews:
                    await Actor.push_data(reviews)
                    await safe_charge("result", len(reviews))
                    total_pushed += len(reviews)
                    Actor.log.info(f"Pushed {len(reviews)} reviews (total={total_pushed})")

        Actor.log.info(f"Done! Total App Store reviews extracted: {total_pushed}")
