#!/usr/bin/env python3
"""Upload-Post → Instagram Reels and YouTube (Shorts) straight from the master file.
The file goes to Upload-Post in the request itself (up to 4 GB), no Dropbox and no public link.

    python3 scripts/publish_uploadpost.py check                   # key works, profiles and connected accounts
    python3 scripts/publish_uploadpost.py post --video out/final-master.mp4 --text out/post.txt
            [--platform instagram --platform youtube]             # default: both
            [--yt-title "Заголовок"] [--yt-text out/youtube.txt] [--tags a,b,c]
            [--yt-privacy public|unlisted|private]                # default: private
            [--cover out/cover.jpg | --thumb-ms 1500]
            [--no-feed] [--type REELS|STORIES]
            [--at 2026-11-03T09:00:00 --tz Europe/Moscow]         # время выхода у сервиса
            [--send]                                              # без --send только показывает, что уйдёт
    python3 scripts/publish_uploadpost.py status REQUEST_ID
    python3 scripts/publish_uploadpost.py wait REQUEST_ID         # every 20 s until every platform answered

Without --send nothing leaves the machine: the script prints the plan and stops. Publishing needs the
user's explicit yes in chat, then the same command is run again with --send.

Settings in video/.env: UPLOAD_POST_API_KEY (app.upload-post.com → API Keys), UPLOAD_POST_USER
(the profile name that holds the connected Instagram and YouTube). The key is never printed.
Python standard library only. Endpoints and fields follow docs.upload-post.com.
"""
import argparse, json, mimetypes, os, sys, time, urllib.error, urllib.parse, urllib.request, uuid

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from publish_dropbox import env  # noqa: E402

API = "https://api.upload-post.com"
UA = "delai-reels/1.0"
IG_LIMIT = 2200


def die(msg):
    sys.exit(f"Upload-Post: {msg}")


def key():
    k = env("UPLOAD_POST_API_KEY")
    if not k:
        die("нет UPLOAD_POST_API_KEY в video/.env (SERVICES.md → Upload-Post)")
    return k


def call(method, path, query=None, body=None, headers=None, timeout=60):
    k = key()
    url = API + path + ("?" + urllib.parse.urlencode(query) if query else "")
    h = {"Authorization": f"Apikey {k}", "User-Agent": UA, **(headers or {})}
    req = urllib.request.Request(url, data=body, headers=h, method=method)
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            raw = r.read().decode()
    except urllib.error.HTTPError as e:
        text = e.read().decode(errors="replace").replace(k, "<ключ скрыт>")[:500]
        if e.code in (401, 403):
            die(f"ключ не принят ({e.code}) — создай новый на app.upload-post.com → API Keys. {text}")
        if e.code == 429:
            die("лимит запросов, подожди минуту")
        die(f"ответил {e.code}: {text}")
    except urllib.error.URLError as e:
        die(f"нет связи с api.upload-post.com ({e.reason}). Из России он может не открываться — нужен VPN или туннель")
    try:
        return json.loads(raw)
    except ValueError:
        die(f"не JSON в ответе: {raw[:200]}")


class Multipart:
    """Streams text fields and files without loading the video into memory."""

    def __init__(self, fields):
        self.boundary = uuid.uuid4().hex
        self.parts = []  # bytes or (path, size)
        self.length = 0
        for name, value in fields:
            if isinstance(value, tuple):  # (path,)
                path = value[0]
                fname = os.path.basename(path)
                ctype = mimetypes.guess_type(fname)[0] or "application/octet-stream"
                head = (f'--{self.boundary}\r\nContent-Disposition: form-data; name="{name}"; '
                        f'filename="{fname}"\r\nContent-Type: {ctype}\r\n\r\n').encode()
                self._add(head)
                size = os.path.getsize(path)
                self.parts.append((path, size))
                self.length += size
                self._add(b"\r\n")
            else:
                self._add((f'--{self.boundary}\r\nContent-Disposition: form-data; name="{name}"\r\n\r\n'
                           f"{value}\r\n").encode())
        self._add(f"--{self.boundary}--\r\n".encode())
        self._it = self._chunks()
        self._buf = b""

    def _add(self, b):
        self.parts.append(b)
        self.length += len(b)

    def _chunks(self):
        for p in self.parts:
            if isinstance(p, bytes):
                yield p
            else:
                with open(p[0], "rb") as f:
                    while True:
                        c = f.read(1 << 20)
                        if not c:
                            break
                        yield c

    def read(self, n=-1):
        while n < 0 or len(self._buf) < n:
            try:
                self._buf += next(self._it)
            except StopIteration:
                break
        if n < 0:
            out, self._buf = self._buf, b""
        else:
            out, self._buf = self._buf[:n], self._buf[n:]
        return out


def profile_name(explicit=None):
    return explicit or env("UPLOAD_POST_USER") or die("укажи --user или UPLOAD_POST_USER в video/.env")


def check():
    data = call("GET", "/api/uploadposts/users")
    profiles = data.get("profiles") or data.get("users") or []
    if not isinstance(profiles, list):
        profiles = []
    print(f"works: {len(profiles)} profile(s)")
    for p in profiles:
        accounts = p.get("social_accounts") or {}
        names = [f"{net}={'да' if acc else 'нет'}" for net, acc in accounts.items()] if isinstance(accounts, dict) else []
        print(f"  {p.get('username')}: {', '.join(names) or 'аккаунты не подключены'}")


PENDING = {"processing", "pending", "queued", "running", "scheduled", "in_progress", "retrying"}


def show_status(data):
    """One line per platform; returns (done, failed). A platform is final only when it has
    succeeded or its status is no longer a working one: `success: false` alone means "not yet"."""
    results = data.get("results") or []
    final, failed = [], False
    for r in results:
        st = str(r.get("status", "")).lower()
        ok = r.get("success") is True or st in ("completed", "success", "published", "done")
        working = not ok and (st in PENDING or not st)
        if ok:
            print(f"  {r.get('platform')}: вышло  {r.get('post_url') or r.get('url') or ''}", flush=True)
        elif working:
            print(f"  {r.get('platform')}: в работе ({st or 'нет статуса'}, попыток {r.get('attempts', 0)})", flush=True)
        else:
            failed = True
            print(f"  {r.get('platform')}: ОШИБКА {st} {r.get('error_code', '')} {r.get('message', '')} {r.get('error', '')}", flush=True)
        final.append(not working)
    print(f"{data.get('status', '?')}  {data.get('completed', 0)}/{data.get('total', len(results))}  {data.get('message', '')}", flush=True)
    return bool(results) and all(final), failed


def post(a):
    if not os.path.isfile(a.video):
        die(f"нет файла {a.video}")
    caption = open(a.text).read().strip()
    platforms = a.platform or ["instagram", "youtube"]
    if "instagram" in platforms and len(caption) > IG_LIMIT:
        die(f"подпись {len(caption)} знаков, у Instagram предел {IG_LIMIT}")
    first_line = caption.splitlines()[0] if caption else "Видео"
    yt_title = (a.yt_title or first_line)[:100]
    yt_text = open(a.yt_text).read().strip() if a.yt_text else caption
    if a.cover and not os.path.isfile(a.cover):
        die(f"нет обложки {a.cover}")

    f = [("user", profile_name(a.user)), ("title", first_line[:100]), ("description", caption),
         ("async_upload", "true")]
    f += [("platform[]", p) for p in platforms]
    f.append(("video", (a.video,)))
    if "instagram" in platforms:
        f += [("instagram_title", first_line[:100]), ("instagram_description", caption),
              ("media_type", a.type), ("share_to_feed", "false" if a.no_feed else "true")]
        if a.cover:
            f.append(("cover_image", (a.cover,)))
        elif a.thumb_ms is not None:
            f.append(("thumb_offset", str(a.thumb_ms)))
    if "youtube" in platforms:
        f += [("youtube_title", yt_title), ("youtube_description", yt_text), ("privacyStatus", a.yt_privacy),
              ("selfDeclaredMadeForKids", "false")]
        if a.tags:
            f += [("tags[]", t.strip()) for t in a.tags.split(",") if t.strip()]
        if a.cover:
            f.append(("thumbnail", (a.cover,)))
    if a.at:
        f += [("scheduled_date", a.at), ("timezone", a.tz)]

    size_mb = os.path.getsize(a.video) / 1e6
    print(f"профиль: {profile_name(a.user)}   площадки: {', '.join(platforms)}   файл: {a.video} ({size_mb:.0f} МБ)")
    print(f"выход: {'сразу' if not a.at else a.at + ' ' + a.tz}   Instagram: {a.type}"
          f"{'' if a.no_feed else ' + в ленту'}   YouTube: {a.yt_privacy}   обложка: "
          f"{a.cover or (str(a.thumb_ms) + ' мс' if a.thumb_ms is not None else 'кадр по умолчанию')}")
    if "youtube" in platforms:
        print(f"YouTube-заголовок: {yt_title}")
    print(f"подпись ({len(caption)} знаков):\n{caption}")
    if not a.send:
        print("\nЭто проверка, ничего не отправлено. Опубликовать — то же самое с --send, после «да» пользователя.")
        return
    body = Multipart(f)
    res = call("POST", "/api/upload", body=body,
               headers={"Content-Type": f"multipart/form-data; boundary={body.boundary}",
                        "Content-Length": str(body.length)}, timeout=3600)
    rid = res.get("request_id") or res.get("job_id")
    print(json.dumps(res, ensure_ascii=False)[:600])
    if rid:
        print(f"request_id: {rid}\nдальше: publish_uploadpost.py wait {rid}")
    elif not res.get("success", True):
        sys.exit(1)


def status_params(rid):
    return {"job_id": rid} if rid.startswith("job") else {"request_id": rid}


def main():
    p = argparse.ArgumentParser()
    sub = p.add_subparsers(dest="cmd", required=True)
    sub.add_parser("check")
    sp = sub.add_parser("post")
    sp.add_argument("--video", required=True)
    sp.add_argument("--text", required=True, help="file with the Instagram caption (YouTube description by default)")
    sp.add_argument("--user", help="profile name, default UPLOAD_POST_USER")
    sp.add_argument("--platform", action="append", choices=["instagram", "youtube"])
    sp.add_argument("--yt-title")
    sp.add_argument("--yt-text", help="file with a separate YouTube description")
    sp.add_argument("--tags", help="YouTube tags, comma separated")
    sp.add_argument("--yt-privacy", default="private", choices=["public", "unlisted", "private"])
    sp.add_argument("--cover", help="cover picture (JPEG/PNG) for Instagram and YouTube")
    sp.add_argument("--thumb-ms", type=int, help="Instagram cover frame, ms from the start")
    sp.add_argument("--no-feed", action="store_true")
    sp.add_argument("--type", default="REELS", choices=["REELS", "STORIES"])
    sp.add_argument("--at", help="local time, ISO 8601 without zone, e.g. 2026-11-03T09:00:00")
    sp.add_argument("--tz", default="Europe/Moscow")
    sp.add_argument("--send", action="store_true", help="really publish (only after the user's yes)")
    st = sub.add_parser("status")
    st.add_argument("id")
    wt = sub.add_parser("wait")
    wt.add_argument("id")
    wt.add_argument("--every", type=int, default=20)
    wt.add_argument("--hours", type=float, default=2)
    a = p.parse_args()

    if a.cmd == "check":
        check()
    elif a.cmd == "post":
        post(a)
    elif a.cmd == "status":
        show_status(call("GET", "/api/uploadposts/status", status_params(a.id)))
    elif a.cmd == "wait":
        deadline = time.time() + a.hours * 3600
        while True:
            done, failed = show_status(call("GET", "/api/uploadposts/status", status_params(a.id)))
            if done:
                sys.exit(1 if failed else 0)
            if time.time() > deadline:
                die("не дождались — посмотри в app.upload-post.com → History")
            time.sleep(a.every)


if __name__ == "__main__":
    main()
