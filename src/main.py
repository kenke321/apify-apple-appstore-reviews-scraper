from __future__ import annotations

import asyncio
import re
import xml.etree.ElementTree as ET
from typing import Any

import httpx
from apify import Actor

HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) "
        "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
    ),
    "Accept": "application/json, application/atom+xml, application/xml, text/xml, */*",
    "Accept-Language": "en-US,en;q=0.9",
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


def parse_xml_entries(xml_bytes: bytes) -> list[dict[str, Any]]:
    """Parse Apple RSS Atom XML into the same normalized entry structure as JSON."""
    entries: list[dict[str, Any]] = []
    try:
        root = ET.fromstring(xml_bytes)
    except Exception:
        return entries
    for elem in root:
        if elem.tag.split("}")[-1] != "entry":
            continue
        item: dict[str, str] = {}
        author_name = ""
        for child in elem:
            tag = child.tag.split("}")[-1]
            if tag == "author":
                for ac in child:
                    if ac.tag.split("}")[-1] == "name" and ac.text:
                        author_name = ac.text.strip()
            elif child.text:
                if tag == "content" and child.attrib.get("type") == "html":
                    continue
                item[tag] = child.text.strip()
        if "rating" not in item:
            continue
        entries.append(
            {
                "id": {"label": item.get("id", "")},
                "im:rating": {"label": item.get("rating", "0")},
                "title": {"label": item.get("title", "")},
                "content": {"label": item.get("content", "")},
                "author": {"name": {"label": author_name}},
                "im:version": {"label": item.get("version", "")},
                "updated": {"label": item.get("updated", "")},
                "im:voteSum": {"label": item.get("voteSum", "0")},
            }
        )
    return entries


async def fetch_page_entries(
    direct_client: httpx.AsyncClient,
    proxy_config: Any | None,
    country: str,
    app_id: str,
    page: int,
) -> list[dict[str, Any]]:
    json_url = (
        f"https://itunes.apple.com/{country}/rss/customerreviews/"
        f"page={page}/id={app_id}/sortby=mostrecent/json"
    )
    xml_url = (
        f"https://itunes.apple.com/{country}/rss/customerreviews/"
        f"page={page}/id={app_id}/sortby=mostrecent/xml"
    )

    # 1. Try direct JSON
    try:
        r = await direct_client.get(json_url, timeout=15.0)
        if r.status_code == 200:
            entries = (r.json().get("feed") or {}).get("entry") or []
            if isinstance(entries, dict):
                entries = [entries]
            if entries:
                return entries
        else:
            Actor.log.warning(f"Direct RSS JSON HTTP {r.status_code} (page={page}, app={app_id})")
    except Exception as exc:
        Actor.log.warning(f"Direct RSS JSON error: {exc}")

    # 2. Try direct XML
    try:
        r = await direct_client.get(xml_url, timeout=15.0)
        if r.status_code == 200:
            entries = parse_xml_entries(r.content)
            if entries:
                return entries
        else:
            Actor.log.warning(f"Direct RSS XML HTTP {r.status_code} (page={page}, app={app_id})")
    except Exception as exc:
        Actor.log.warning(f"Direct RSS XML error: {exc}")

    # 3. Retry via Apify Proxy (when running in Apify Cloud)
    if proxy_config is not None:
        for attempt in range(2):
            proxy_url = await proxy_config.new_url()
            try:
                async with httpx.AsyncClient(
                    headers=HEADERS, proxy=proxy_url, follow_redirects=True, timeout=20.0
                ) as pclient:
                    r = await pclient.get(json_url)
                    if r.status_code == 200:
                        entries = (r.json().get("feed") or {}).get("entry") or []
                        if isinstance(entries, dict):
                            entries = [entries]
                        if entries:
                            return entries
                    Actor.log.warning(f"Proxy RSS JSON HTTP {r.status_code} (attempt={attempt+1})")
            except Exception as exc:
                Actor.log.warning(f"Proxy RSS error (attempt={attempt+1}): {exc}")

    return []


async def fetch_app_reviews(
    direct_client: httpx.AsyncClient,
    proxy_config: Any | None,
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
        entries = await fetch_page_entries(direct_client, proxy_config, country, app_id, page)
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

        proxy_config = None
        try:
            proxy_config = await Actor.create_proxy_configuration(
                actor_proxy_input={"useApifyProxy": True}
            )
        except Exception:
            proxy_config = None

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
                    client, proxy_config, aid, meta, country, max_reviews, max_rating
                )
                if reviews:
                    await Actor.push_data(reviews)
                    await safe_charge("result", len(reviews))
                    total_pushed += len(reviews)
                    Actor.log.info(f"Pushed {len(reviews)} reviews (total={total_pushed})")

        Actor.log.info(f"Done! Total App Store reviews extracted: {total_pushed}")
