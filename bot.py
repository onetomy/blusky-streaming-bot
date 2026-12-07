import json
import os
import random
import re
from datetime import datetime, timedelta, timezone
import requests
from atproto import Client, client_utils

TMDB_API_KEY = os.environ.get("TMDB_API_KEY")
BSKY_HANDLE = os.environ.get("BSKY_HANDLE")
BSKY_APP_PASSWORD = os.environ.get("BSKY_APP_PASSWORD")

STATE_FILE = "posted_movies.json"
MAX_BSKY_CHARS = 300
MAX_BLOB_BYTES = 950_000

PROVIDERS_ROTATION = [
    (8, "Netflix"),
    (1899, "Max"),
    (1773, "SkyShowtime"),
    (119, "Amazon Prime Video"),
    (337, "Disney Plus"),
    (350, "Apple TV Plus"),
]

PROVIDER_IDS = dict(PROVIDERS_ROTATION)

ALLOWED_PROVIDERS = {
    "Netflix",
    "Max",
    "HBO Max",
    "SkyShowtime",
    "Amazon Prime Video",
    "Disney Plus",
    "Apple TV Plus",
    "Apple TV+",
}

APPLE_VARIANTS = {"Apple TV Plus", "Apple TV+"}

GENRES_MAP = {
    28: "Acțiune",
    12: "Aventură",
    16: "Animație",
    35: "Comedie",
    80: "Crimă",
    99: "Documentar",
    18: "Dramă",
    10751: "Familie",
    14: "Fantezie",
    36: "Istoric",
    27: "Horror",
    10402: "Muzică",
    9648: "Mister",
    10749: "Romantic",
    878: "SF",
    10770: "Film TV",
    53: "Thriller",
    10752: "Război",
    37: "Western",
}

COUNTRIES_MAP = {
    "US": "Statele Unite",
    "RO": "România",
    "GB": "Marea Britanie",
    "FR": "Franța",
    "DE": "Germania",
    "ES": "Spania",
    "IT": "Italia",
    "CA": "Canada",
    "JP": "Japonia",
    "KR": "Coreea de Sud",
    "AU": "Australia",
    "SE": "Suedia",
    "NO": "Norvegia",
    "DK": "Danemarca",
    "PL": "Polonia",
    "BE": "Belgia",
    "TR": "Turcia",
    "MX": "Mexic",
    "BR": "Brazilia",
    "IN": "India",
    "CN": "China",
}


def validate_env():
    missing = [
        name
        for name, val in [
            ("TMDB_API_KEY", TMDB_API_KEY),
            ("BSKY_HANDLE", BSKY_HANDLE),
            ("BSKY_APP_PASSWORD", BSKY_APP_PASSWORD),
        ]
        if not val
    ]
    if missing:
        raise RuntimeError(f"Lipsesc variabilele de mediu: {', '.join(missing)}")


def load_state():
    if os.path.exists(STATE_FILE):
        with open(STATE_FILE, "r", encoding="utf-8") as f:
            try:
                data = json.load(f)
                if isinstance(data, list):
                    posted_ids = {
                        item["id"] if isinstance(item, dict) else item
                        for item in data
                    }
                    history = [item for item in data if isinstance(item, dict)]
                    return posted_ids, history
            except json.JSONDecodeError:
                return set(), []
    return set(), []


def save_state(history):
    with open(STATE_FILE, "w", encoding="utf-8") as f:
        json.dump(history[-200:], f, indent=2, ensure_ascii=False)


def tmdb_get(path, params=None):
    q = {"api_key": TMDB_API_KEY}
    if params:
        q.update(params)
    resp = requests.get(f"https://api.themoviedb.org/3{path}", params=q, timeout=15)
    resp.raise_for_status()
    return resp.json()


def get_streaming_providers(movie_id):
    res = tmdb_get(f"/movie/{movie_id}/watch/providers")
    ro_providers = res.get("results", {}).get("RO", {})
    flatrate = ro_providers.get("flatrate", [])

    matched = []
    seen = set()
    for p in flatrate:
        name = p.get("provider_name")
        if name in ALLOWED_PROVIDERS and name not in seen:
            seen.add(name)
            matched.append(name)

    return matched


def get_movie_extras(movie_id):
    cast_res = tmdb_get(f"/movie/{movie_id}/credits")
    cast = [actor["name"] for actor in cast_res.get("cast", [])[:3] if actor.get("name")]

    videos_res = tmdb_get(f"/movie/{movie_id}/videos")
    trailer_url = None
    for v in videos_res.get("results", []):
        if v.get("site") == "YouTube" and v.get("type") in ["Trailer", "Teaser"] and v.get("key"):
            trailer_url = f"https://www.youtube.com/watch?v={v.get('key')}"
            break

    return cast, trailer_url


def ordered_providers_for_run(history):
    names = [name for _, name in PROVIDERS_ROTATION]
    if not history:
        start_idx = random.randrange(len(PROVIDERS_ROTATION))
        return PROVIDERS_ROTATION[start_idx:] + PROVIDERS_ROTATION[:start_idx]

    last_provider = history[-1].get("provider")
    if last_provider in names:
        next_idx = (names.index(last_provider) + 1) % len(PROVIDERS_ROTATION)
        return PROVIDERS_ROTATION[next_idx:] + PROVIDERS_ROTATION[:next_idx]

    return list(PROVIDERS_ROTATION)


def search_provider_movies(provider_id, provider_name, posted_ids, days_back=90):
    today = datetime.now(timezone.utc).date()
    start_date = today - timedelta(days=days_back)

    for page in (1, 2, 3):
        params = {
            "watch_region": "RO",
            "with_watch_providers": str(provider_id),
            "with_watch_monetization_types": "flatrate",
            "sort_by": "popularity.desc",
            "language": "ro-RO",
            "page": page,
        }
        if days_back is not None:
            params["primary_release_date.gte"] = start_date.strftime("%Y-%m-%d")
            params["primary_release_date.lte"] = today.strftime("%Y-%m-%d")

        res = tmdb_get("/discover/movie", params)
        results = res.get("results", [])
        if not results:
            break

        for movie in results:
            m_id = movie.get("id")
            if not m_id or m_id in posted_ids:
                continue
            providers = get_streaming_providers(m_id)
            if providers:
                ordered = [provider_name] + [p for p in providers if p != provider_name]
                return movie, ordered

    return None, None


def fetch_candidate_movie(posted_ids, history):
    ordered_list = ordered_providers_for_run(history)

    # Pasul 1: caută titluri din ultimele 90 de zile pe fiecare platformă în ordinea rotației
    for pid, pname in ordered_list:
        movie, providers = search_provider_movies(pid, pname, posted_ids, days_back=90)
        if movie:
            print(f"Selectat [{pname}] (ultimele 90 zile): {movie.get('title') or movie.get('original_title')}")
            return movie, providers

    # Pasul 2 (fallback): caută orice titlu disponibil pe RO pe platformele din rotație, fără limită de dată
    for pid, pname in ordered_list:
        movie, providers = search_provider_movies(pid, pname, posted_ids, days_back=None)
        if movie:
            print(f"Selectat [{pname}] (catalog general RO): {movie.get('title') or movie.get('original_title')}")
            return movie, providers

    return None, None


def download_bytes(url, timeout=15):
    try:
        resp = requests.get(url, timeout=timeout)
        if resp.status_code == 200 and 0 < len(resp.content) <= MAX_BLOB_BYTES:
            return resp.content
    except Exception:
        pass
    return None


def download_poster(poster_path):
    if not poster_path:
        return None
    return download_bytes(f"https://image.tmdb.org/t/p/w500{poster_path}", timeout=15)


def download_youtube_thumb(youtube_url):
    match = re.search(r"[?&]v=([a-zA-Z0-9_-]+)", youtube_url)
    if not match:
        return None
    video_id = match.group(1)
    return download_bytes(f"https://img.youtube.com/vi/{video_id}/hqdefault.jpg", timeout=10)


def clean_hashtag(text):
    cleaned = re.sub(r"[^a-zA-Z0-9]", "", text)
    return f"#{cleaned}" if cleaned else ""


def build_post_builder(movie, providers, cast):
    title = movie.get("title") or movie.get("original_title") or "Titlu indisponibil"
    main_provider = providers[0]

    release_date = movie.get("release_date", "")
    year = f" ({release_date[:4]})" if len(release_date) >= 4 else ""

    origin_countries = movie.get("origin_country", [])
    raw_country = origin_countries[0] if origin_countries else "US"
    country_name = COUNTRIES_MAP.get(raw_country, raw_country)

    genre_ids = movie.get("genre_ids", [])
    genres = [GENRES_MAP.get(gid) for gid in genre_ids if gid in GENRES_MAP]
    genres_str = ", ".join(genres[:2]) if genres else "Film"

    cast_str = ", ".join(cast) if cast else ""
    tmdb_url = f"https://www.themoviedb.org/movie/{movie['id']}"

    provider_tag = clean_hashtag(main_provider)
    tags = [t for t in ["#FilmeNoi", "#StreamingRomania", "#Cinema", provider_tag] if t]
    hashtags_line = " ".join(tags)

    header = f"{main_provider} : Premieră Streaming România\n\n"
    movie_info = f"{title}{year}\n{genres_str}, {country_name}\n"
    cast_line = f"Cu: {cast_str}\n\n" if cast_str else "\n"
    link_label = "Detalii"
    tail = f"\n{hashtags_line}"

    raw_overview = " ".join((movie.get("overview") or "").split())

    def assemble(overview_text):
        tb = client_utils.TextBuilder()
        tb.text(header)
        tb.text(movie_info)
        if overview_text:
            tb.text(f"{overview_text}\n")
        if cast_str:
            tb.text(cast_line)
        tb.link(link_label, tmdb_url)
        tb.text(tail)
        return tb

    def text_len(builder):
        built = builder.build_text()
        txt = getattr(built, "text", built)
        return len(str(txt))

    tb = assemble("")
    current_len = text_len(tb)
    budget = MAX_BSKY_CHARS - current_len - 1

    overview = ""
    if raw_overview and budget > 25:
        if len(raw_overview) <= budget:
            overview = raw_overview
        else:
            cut = raw_overview[: budget - 1]
            if " " in cut:
                cut = cut.rsplit(" ", 1)[0]
            overview = f"{cut}…"

    tb = assemble(overview)
    if text_len(tb) > MAX_BSKY_CHARS:
        tb = assemble("")

    return tb


def post_to_bsky(movie, providers):
    title = movie.get("title") or movie.get("original_title") or "Film"
    main_provider = providers[0]
    cast, trailer_url = get_movie_extras(movie["id"])
    tb = build_post_builder(movie, providers, cast)

    client = Client()
    client.login(BSKY_HANDLE, BSKY_APP_PASSWORD)

    if trailer_url:
        thumb_bytes = download_youtube_thumb(trailer_url) or download_poster(movie.get("poster_path"))
        external_data = {
            "uri": trailer_url,
            "title": f"{title} - Trailer Oficial",
            "description": f"Trailer oficial pentru {title}",
        }
        if thumb_bytes:
            thumb_upload = client.upload_blob(thumb_bytes)
            external_data["thumb"] = thumb_upload.blob

        client.send_post(
            text=tb,
            embed={
                "$type": "app.bsky.embed.external",
                "external": external_data,
            },
            langs=["ro"],
        )
        print(f"Postat cu card video: {title} ({main_provider})")
    else:
        poster_bytes = download_poster(movie.get("poster_path"))
        if poster_bytes:
            upload_resp = client.upload_blob(poster_bytes)
            client.send_post(
                text=tb,
                embed={
                    "$type": "app.bsky.embed.images",
                    "images": [
                        {
                            "alt": f"Poster oficial {title}",
                            "image": upload_resp.blob,
                        }
                    ],
                },
                langs=["ro"],
            )
            print(f"Postat cu poster: {title} ({main_provider})")
        else:
            client.send_post(text=tb, langs=["ro"])
            print(f"Postat doar text: {title} ({main_provider})")


def main():
    validate_env()
    posted_ids, history = load_state()
    movie, providers = fetch_candidate_movie(posted_ids, history)

    if not movie:
        print("Nu au fost găsite noutăți pe platformele selectate.")
        return

    post_to_bsky(movie, providers)

    history.append({
        "id": movie["id"],
        "provider": providers[0],
        "date": datetime.now(timezone.utc).strftime("%Y-%m-%d"),
    })
    save_state(history)


if __name__ == "__main__":
    main()
