"""Filewise backend: serves the static front end and the JSON API. Entry point: create_app()."""
import functools
import logging
import secrets
import shutil
import sqlite3
import threading
import time
import uuid
import zipfile
from pathlib import Path

from flask import Blueprint, Flask, abort, g, jsonify, request, send_file, session
from werkzeug.exceptions import HTTPException
from werkzeug.security import check_password_hash, generate_password_hash
from werkzeug.utils import secure_filename

from backend import converters as C
from backend import settings
from backend.paths import DATA_DIR, DB, OUTPUTS, ROOT, UPLOADS

FILE_TTL, PLANS, MB = settings.FILE_TTL, settings.PLANS, 1024 * 1024
bp = Blueprint("main", __name__)
log = logging.getLogger("converter")

SCHEMA = """
CREATE TABLE IF NOT EXISTS users(
  id INTEGER PRIMARY KEY, name TEXT NOT NULL, email TEXT UNIQUE NOT NULL, password TEXT NOT NULL,
  role TEXT NOT NULL DEFAULT 'user', plan TEXT NOT NULL DEFAULT 'free', active INTEGER NOT NULL DEFAULT 1,
  created_at INTEGER NOT NULL);
CREATE TABLE IF NOT EXISTS conversions(
  id TEXT PRIMARY KEY, user_id INTEGER REFERENCES users(id) ON DELETE SET NULL, ip TEXT, tool TEXT NOT NULL,
  input_name TEXT, output_name TEXT, output_path TEXT, size_in INTEGER, size_out INTEGER,
  status TEXT NOT NULL, error TEXT, duration_ms INTEGER, created_at INTEGER NOT NULL);
CREATE INDEX IF NOT EXISTS ix_conv_user ON conversions(user_id, created_at);
CREATE INDEX IF NOT EXISTS ix_conv_ip ON conversions(ip, created_at);
CREATE TABLE IF NOT EXISTS favorites(user_id INTEGER REFERENCES users(id) ON DELETE CASCADE, tool TEXT, PRIMARY KEY(user_id, tool));
"""


def db():
    if "db" not in g:
        g.db = sqlite3.connect(DB, timeout=10)
        g.db.row_factory = sqlite3.Row
        g.db.execute("PRAGMA foreign_keys=ON")
    return g.db


@bp.teardown_app_request
def close_db(_):
    if (conn := g.pop("db", None)) is not None:
        conn.close()




def err(msg, code=400):
    return jsonify(error=msg), code


@bp.app_errorhandler(HTTPException)
def http_error(e):
    if request.path.startswith("/api/"):
        msg = "File too large" if e.code == 413 else e.description
        return err(msg, e.code)
    if e.code == 404 and (ROOT / "404.html").is_file():  # API-only deploys have no pages
        return send_file(ROOT / "404.html", max_age=0), 404
    return e


def current_user():
    if "user" not in g:
        uid = session.get("uid")
        g.user = db().execute("SELECT * FROM users WHERE id=? AND active=1", (uid,)).fetchone() if uid else None
    return g.user


def user_json(u):
    return u and {k: u[k] for k in ("id", "name", "email", "role", "plan", "created_at")}


def login_required(fn):
    @functools.wraps(fn)
    def wrapped(*a, **kw):
        if not current_user():
            return err("Please log in", 401)
        return fn(*a, **kw)
    return wrapped


def admin_required(fn):
    @functools.wraps(fn)
    @login_required
    def wrapped(*a, **kw):
        if current_user()["role"] != "admin":
            return err("Admins only", 403)
        return fn(*a, **kw)
    return wrapped


def client_ip():
    # Behind Render (and Netlify's /api proxy) remote_addr is the proxy, which would make every guest share one daily
    # limit. ponytail: trusts the client's first X-Forwarded-For hop, so a guest can fake it to dodge the guest limit;
    # pin a proxy count (werkzeug ProxyFix) if that matters.
    fwd = request.headers.get("X-Forwarded-For", "") if settings.BEHIND_PROXY else ""
    return fwd.split(",")[0].strip() or request.remote_addr or "?"


def today_start():
    t = time.localtime()
    return int(time.mktime((t.tm_year, t.tm_mon, t.tm_mday, 0, 0, 0, 0, 0, -1)))


def used_today(u):
    if u:
        q, a = "user_id=?", u["id"]
    else:
        q, a = "user_id IS NULL AND ip=?", client_ip()
    return db().execute(f"SELECT COUNT(*) FROM conversions WHERE {q} AND created_at>=? AND status='done'",
                        (a, today_start())).fetchone()[0]


# ---------------------------------------------------------------- pages

PAGES = {"index", "tools", "tool", "auth", "dashboard", "pricing", "admin", "about", "privacy", "404"}
ROOT_FILES = {"sw.js", "manifest.webmanifest"}
ASSET_DIRS = {"assets", "brand"}


@bp.get("/")
@bp.get("/<path:path>")
def page(path="index"):
    """Pages are served by name (/tools or /tools.html); assets only from assets/ and brand/."""
    name = path[:-5] if path.endswith(".html") else path
    if name in PAGES:
        return send_file(ROOT / f"{name}.html", max_age=0)
    p = (ROOT / path).resolve()
    inside = ROOT in p.parents
    if inside and (path in ROOT_FILES or p.relative_to(ROOT).parts[0] in ASSET_DIRS) and p.is_file():
        return send_file(p, max_age=0)  # revalidate via ETag: a long max-age mixed old and new JS after updates
    abort(404)


# ---------------------------------------------------------------- auth

@bp.post("/api/signup")
def signup():
    d = request.get_json(silent=True) or {}
    name, email, pw = (d.get("name") or "").strip(), (d.get("email") or "").strip().lower(), d.get("password") or ""
    if not name or len(name) > 80:
        return err("Enter your name")
    if "@" not in email or "." not in email.split("@")[-1] or len(email) > 200:
        return err("Enter a valid email")
    if len(pw) < 8:
        return err("Password must be at least 8 characters")
    con = db()
    first = con.execute("SELECT COUNT(*) FROM users").fetchone()[0] == 0
    try:
        cur = con.execute("INSERT INTO users(name,email,password,role,created_at) VALUES(?,?,?,?,?)",
                          (name, email, generate_password_hash(pw), "admin" if first else "user", int(time.time())))
        con.commit()
    except sqlite3.IntegrityError:
        return err("An account with this email already exists", 409)
    session.clear()
    session.permanent = True
    session["uid"] = cur.lastrowid
    return jsonify(user=user_json(current_user()))


@bp.post("/api/login")
def login():
    d = request.get_json(silent=True) or {}
    u = db().execute("SELECT * FROM users WHERE email=?", ((d.get("email") or "").strip().lower(),)).fetchone()
    if not u or not check_password_hash(u["password"], d.get("password") or ""):
        return err("Wrong email or password", 401)
    if not u["active"]:
        return err("This account is disabled", 403)
    session.clear()
    session.permanent = True
    session["uid"] = u["id"]
    return jsonify(user=user_json(u))


@bp.post("/api/logout")
def logout():
    session.clear()
    return jsonify(ok=True)


@bp.get("/api/me")
def me():
    u = current_user()
    plan = u["plan"] if u else "guest"
    return jsonify(user=user_json(u), plan=plan, limits=PLANS[plan], used_today=used_today(u))


@bp.post("/api/plan")
@login_required
def set_plan():
    plan = (request.get_json(silent=True) or {}).get("plan")
    if plan not in ("free", "pro"):
        return err("Unknown plan")
    # ponytail: demo billing; plug Stripe Checkout + webhook here to set plan after payment
    db().execute("UPDATE users SET plan=? WHERE id=?", (plan, current_user()["id"]))
    db().commit()
    return jsonify(plan=plan)


# ---------------------------------------------------------------- tools & conversion

@bp.get("/api/tools")
def tools():
    return jsonify(tools=[C.public(t) for t in C.TOOLS.values()], categories=C.CATEGORIES)


@bp.post("/api/convert/<tool_id>")
def convert(tool_id):
    tool = C.TOOLS.get(tool_id)
    if not tool:
        return err("Unknown tool", 404)
    u = current_user()
    lim = PLANS[u["plan"] if u else "guest"]
    if lim["daily"] is not None and used_today(u) >= lim["daily"]:
        return err(f"Daily limit of {lim['daily']} conversions reached. "
                   + ("Upgrade to Pro for unlimited." if u else "Sign up free for more."), 429)
    files = [f for f in request.files.getlist("files") if f and f.filename]
    if not files:
        return err("Please choose a file")
    if len(files) > 1 and not tool["multiple"]:
        return err("This tool takes one file at a time")
    if len(files) > 30:
        return err("Maximum 30 files per conversion")

    job = uuid.uuid4().hex
    in_dir, out_dir = UPLOADS / job, OUTPUTS / job
    out_dir.mkdir(parents=True)
    inputs, total, error_detail = [], 0, None
    try:
        for i, f in enumerate(files):
            name = secure_filename(f.filename) or f"file{i}"
            if "." not in name:  # secure_filename can eat non-ASCII names; keep the extension
                name = f"file{i}{Path(f.filename).suffix.lower()}"
            if Path(name).suffix.lower() not in tool["accepts"]:
                raise C.UserError(f"{f.filename}: unsupported file type. Use {', '.join(tool['accepts'])}")
            p = in_dir / str(i) / name
            p.parent.mkdir(parents=True)
            f.save(p)
            total += p.stat().st_size
        if total > lim["mb"] * MB:
            raise C.UserError(f"Files exceed your {lim['mb']} MB limit" + ("" if u and u["plan"] == "pro" else ". Upgrade for bigger files."))
        for o in tool["options"]:
            if o.get("required") and not request.form.get(o["name"]):
                raise C.UserError(f"'{o['label']}' is required")

        t0 = time.time()
        result = tool["fn"](inputs := [p for p in sorted(in_dir.glob("*/*"), key=lambda x: int(x.parent.name))],
                            out_dir, request.form.to_dict())
        results = [Path(r) for r in (result if isinstance(result, list) else [result])]
        if len(results) == 1:
            final = results[0]
        else:
            final = out_dir / f"{inputs[0].stem}-{tool_id}.zip"
            with zipfile.ZipFile(final, "w", zipfile.ZIP_DEFLATED) as z:
                for r in results:
                    z.write(r, r.name)
        status, error, ms = "done", None, int((time.time() - t0) * 1000)
    except C.UserError as e:
        status, error, final, ms = "failed", str(e), None, 0
    except Exception as e:
        log.exception("conversion %s failed", tool_id)
        status, error, final, ms = "failed", "Conversion failed: the file may be corrupt or unsupported", None, 0
        error_detail = str(e)[:500]
    finally:
        shutil.rmtree(in_dir, ignore_errors=True)
        shutil.rmtree(out_dir.parent / (out_dir.name + "_work"), ignore_errors=True)

    db().execute("INSERT INTO conversions VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?)",
                 (job, u["id"] if u else None, client_ip(), tool_id, ", ".join(f.filename for f in files)[:300],
                  final.name if final else None, str(final) if final else None, total,
                  final.stat().st_size if final else None, status,
                  error_detail or error, ms, int(time.time())))
    db().commit()
    if not final:
        shutil.rmtree(out_dir, ignore_errors=True)
        return err(error, 400)
    return jsonify(id=job, filename=final.name, size=final.stat().st_size, size_in=total,
                   ms=ms, download=f"/api/download/{job}", expires_in=FILE_TTL)


def own_conversion(cid):
    row = db().execute("SELECT * FROM conversions WHERE id=?", (cid,)).fetchone()
    if not row:
        abort(404, "Not found")
    u = current_user()
    if row["user_id"] and not (u and (u["id"] == row["user_id"] or u["role"] == "admin")):
        abort(403, "Not your file")
    return row


@bp.get("/api/download/<cid>")
def download(cid):
    row = own_conversion(cid)
    p = Path(row["output_path"] or "")
    if row["status"] != "done" or not p.is_file() or OUTPUTS not in p.parents:
        return err("This file has expired: files are deleted after 1 hour", 410)
    return send_file(p, as_attachment=True, download_name=row["output_name"])


# ---------------------------------------------------------------- user data

@bp.get("/api/history")
@login_required
def history():
    rows = db().execute("SELECT id,tool,input_name,output_name,output_path,size_in,size_out,status,error,duration_ms,created_at "
                        "FROM conversions WHERE user_id=? ORDER BY created_at DESC LIMIT 200", (current_user()["id"],)).fetchall()
    out = []
    for r in rows:
        d = dict(r)
        d["available"] = bool(d.pop("output_path") and (OUTPUTS / r["id"]).is_dir())
        out.append(d)
    return jsonify(history=out)


@bp.delete("/api/history/<cid>")
@login_required
def delete_history(cid):
    own_conversion(cid)
    shutil.rmtree(OUTPUTS / secure_filename(cid), ignore_errors=True)
    db().execute("DELETE FROM conversions WHERE id=?", (cid,))
    db().commit()
    return jsonify(ok=True)


@bp.get("/api/stats")
@login_required
def stats():
    uid, con = current_user()["id"], db()
    tot = con.execute("SELECT COUNT(*) n, COALESCE(SUM(size_in),0) b, COALESCE(AVG(duration_ms),0) ms FROM conversions "
                      "WHERE user_id=? AND status='done'", (uid,)).fetchone()
    top = con.execute("SELECT tool, COUNT(*) n FROM conversions WHERE user_id=? AND status='done' GROUP BY tool ORDER BY n DESC LIMIT 6",
                      (uid,)).fetchall()
    return jsonify(total=tot["n"], bytes=tot["b"], avg_ms=int(tot["ms"]), top=[dict(r) for r in top])


@bp.route("/api/favorites", methods=["GET", "POST"])
@login_required
def favorites():
    uid, con = current_user()["id"], db()
    if request.method == "POST":
        t = (request.get_json(silent=True) or {}).get("tool")
        if t not in C.TOOLS:
            return err("Unknown tool")
        if con.execute("DELETE FROM favorites WHERE user_id=? AND tool=?", (uid, t)).rowcount == 0:
            con.execute("INSERT INTO favorites VALUES(?,?)", (uid, t))
        con.commit()
    return jsonify(favorites=[r[0] for r in con.execute("SELECT tool FROM favorites WHERE user_id=?", (uid,))])


@bp.get("/api/health")
def health():
    # readable cross-origin so index.html opened from disk (origin "null") can confirm it's really Filewise
    r = jsonify(ok=True, app="filewise", version=settings.VERSION, tools=len(C.TOOLS))
    r.headers["Access-Control-Allow-Origin"] = "*"
    return r


@bp.get("/api/public-stats")
def public_stats():
    con = db()
    return jsonify(conversions=con.execute("SELECT COUNT(*) FROM conversions WHERE status='done'").fetchone()[0],
                   users=con.execute("SELECT COUNT(*) FROM users").fetchone()[0], tools=len(C.TOOLS))


# ---------------------------------------------------------------- admin

@bp.get("/api/admin/stats")
@admin_required
def admin_stats():
    con = db()
    one = lambda q, *a: con.execute(q, a).fetchone()[0]
    days = con.execute("SELECT date(created_at,'unixepoch','localtime') d, COUNT(*) n FROM conversions "
                       "WHERE created_at>=? GROUP BY d ORDER BY d", (int(time.time()) - 13 * 86400,)).fetchall()
    top = con.execute("SELECT tool, COUNT(*) n FROM conversions GROUP BY tool ORDER BY n DESC LIMIT 8").fetchall()
    return jsonify(users=one("SELECT COUNT(*) FROM users"), pro=one("SELECT COUNT(*) FROM users WHERE plan='pro'"),
                   conversions=one("SELECT COUNT(*) FROM conversions"), today=one("SELECT COUNT(*) FROM conversions WHERE created_at>=?", today_start()),
                   failed=one("SELECT COUNT(*) FROM conversions WHERE status='failed'"),
                   bytes=one("SELECT COALESCE(SUM(size_in),0) FROM conversions"),
                   days=[dict(r) for r in days], top=[dict(r) for r in top])


@bp.get("/api/admin/users")
@admin_required
def admin_users():
    rows = db().execute("SELECT u.id,u.name,u.email,u.role,u.plan,u.active,u.created_at,COUNT(c.id) conversions FROM users u "
                        "LEFT JOIN conversions c ON c.user_id=u.id GROUP BY u.id ORDER BY u.id DESC").fetchall()
    return jsonify(users=[dict(r) for r in rows])


@bp.route("/api/admin/users/<int:uid>", methods=["PATCH", "DELETE"])
@admin_required
def admin_user(uid):
    if uid == current_user()["id"]:
        return err("You can't change your own admin account here")
    con = db()
    if request.method == "DELETE":
        con.execute("DELETE FROM users WHERE id=?", (uid,))
    else:
        d = request.get_json(silent=True) or {}
        allowed = {"role": ("user", "admin"), "plan": ("free", "pro"), "active": (0, 1)}
        for k, ok in allowed.items():
            if k in d:
                if d[k] not in ok:
                    return err(f"Bad value for {k}")
                con.execute(f"UPDATE users SET {k}=? WHERE id=?", (d[k], uid))
    con.commit()
    return jsonify(ok=True)


@bp.get("/api/admin/conversions")
@admin_required
def admin_conversions():
    rows = db().execute("SELECT c.id,c.tool,c.input_name,c.size_in,c.size_out,c.status,c.error,c.duration_ms,c.created_at,c.ip,"
                        "u.email FROM conversions c LEFT JOIN users u ON u.id=c.user_id ORDER BY c.created_at DESC LIMIT 300").fetchall()
    return jsonify(conversions=[dict(r) for r in rows])


# ---------------------------------------------------------------- cleanup

def sweep():
    """Delete job folders older than FILE_TTL."""
    cutoff = time.time() - FILE_TTL
    for base in (OUTPUTS, UPLOADS):
        for d in base.iterdir():
            if d.stat().st_mtime < cutoff:
                shutil.rmtree(d, ignore_errors=True)


def _sweeper():
    while True:
        sweep()
        time.sleep(300)


_sweeper_started = False


def create_app() -> Flask:
    global _sweeper_started
    key_file = DATA_DIR / "secret.key"
    if not settings.SECRET_KEY and not key_file.exists():
        key_file.write_text(secrets.token_hex(32))
    app = Flask(__name__, static_folder=None)
    app.config.update(
        SECRET_KEY=settings.SECRET_KEY or key_file.read_text(),
        MAX_CONTENT_LENGTH=(PLANS["pro"]["mb"] + 5) * MB,
        SESSION_COOKIE_SAMESITE="Lax", SESSION_COOKIE_HTTPONLY=True, SESSION_COOKIE_SECURE=settings.COOKIE_SECURE,
        PERMANENT_SESSION_LIFETIME=60 * 60 * 24 * 30,
    )
    with sqlite3.connect(DB) as c:
        c.execute("PRAGMA journal_mode=WAL")
        c.executescript(SCHEMA)
    app.register_blueprint(bp)
    if not _sweeper_started:
        _sweeper_started = True
        threading.Thread(target=_sweeper, daemon=True).start()
    return app
