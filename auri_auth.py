"""
AuriSearch 邮箱认证：注册验证码、登录、找回密码（163 SMTP）。
配置见 mail_config.json.example 或环境变量 AURISEARCH_SMTP_*。
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import secrets
import smtplib
import sqlite3
import ssl
from datetime import datetime, timedelta
from email.mime.multipart import MIMEMultipart
from email.mime.text import MIMEText
from typing import Any, Dict, Optional, Tuple

_BASE_DIR = os.path.dirname(os.path.abspath(__file__))
AUTH_DB_PATH = os.path.join(_BASE_DIR, "mof_auth.db")
MAIL_CONFIG_PATH = os.path.join(_BASE_DIR, "mail_config.json")

EMAIL_PATTERN = re.compile(r"^[a-zA-Z0-9._%+\-]+@[a-zA-Z0-9.\-]+\.[a-zA-Z]{2,}$")
CODE_TTL_MINUTES = 10
CODE_RESEND_SECONDS = 60
CODE_LENGTH = 6

PURPOSE_REGISTER = "register"
PURPOSE_RESET = "reset_password"


# ---------------------------------------------------------------------------
# 密码
# ---------------------------------------------------------------------------
def hash_password(password: str) -> str:
    salt = secrets.token_hex(16)
    dk = hashlib.pbkdf2_hmac(
        "sha256", password.encode("utf-8"), salt.encode("utf-8"), 200_000
    )
    return f"pbkdf2_sha256${salt}${dk.hex()}"


def verify_password(password: str, stored: str) -> bool:
    try:
        algo, salt, hexd = stored.split("$", 2)
        if algo != "pbkdf2_sha256":
            return False
        dk = hashlib.pbkdf2_hmac(
            "sha256", password.encode("utf-8"), salt.encode("utf-8"), 200_000
        )
        return secrets.compare_digest(dk.hex(), hexd)
    except Exception:
        return False


def validate_email(email: str) -> Optional[str]:
    e = normalize_email(email)
    if not e:
        return "请输入邮箱地址。"
    if not EMAIL_PATTERN.fullmatch(e):
        return "邮箱格式不正确。"
    if len(e) > 254:
        return "邮箱地址过长。"
    return None


def normalize_email(email: str) -> str:
    return (email or "").strip().lower()


def validate_password_strength(password: str) -> Optional[str]:
    p = password or ""
    if len(p) < 8:
        return "密码长度不少于 8 个字符。"
    if not re.search(r"[A-Za-z]", p):
        return "密码需同时包含英文字母与数字。"
    if not re.search(r"\d", p):
        return "密码需同时包含英文字母与数字。"
    return None


def validate_institution(inst: str) -> Optional[str]:
    if not (inst or "").strip():
        return "请填写所属机构。"
    return None


# ---------------------------------------------------------------------------
# 邮件配置
# ---------------------------------------------------------------------------
def load_mail_config() -> Dict[str, Any]:
    cfg: Dict[str, Any] = {
        "smtp_host": os.environ.get("AURISEARCH_SMTP_HOST", "smtp.163.com"),
        "smtp_port": int(os.environ.get("AURISEARCH_SMTP_PORT", "465")),
        "smtp_user": os.environ.get("AURISEARCH_SMTP_USER", "aurisearch@163.com"),
        "smtp_password": os.environ.get("AURISEARCH_SMTP_PASSWORD", ""),
        "mail_from": os.environ.get("AURISEARCH_MAIL_FROM", "aurisearch@163.com"),
        "use_ssl": os.environ.get("AURISEARCH_SMTP_SSL", "1").strip() not in ("0", "false", "False"),
    }
    if os.path.isfile(MAIL_CONFIG_PATH):
        try:
            with open(MAIL_CONFIG_PATH, "r", encoding="utf-8") as f:
                file_cfg = json.load(f)
            if isinstance(file_cfg, dict):
                cfg.update({k: v for k, v in file_cfg.items() if v is not None})
        except (json.JSONDecodeError, OSError):
            pass
    if cfg.get("smtp_password"):
        cfg["configured"] = True
    else:
        cfg["configured"] = False
    return cfg


def mail_config_help_text() -> str:
    return (
        "请在项目目录创建 **mail_config.json**（可复制 `mail_config.json.example`），"
        "或设置环境变量 **AURISEARCH_SMTP_PASSWORD**（163 邮箱的 SMTP 授权码，不是登录密码）。\n\n"
        "163 邮箱需先在网页端开启 SMTP 并生成授权码；发件人：**aurisearch@163.com**。"
    )


def _hash_code(code: str) -> str:
    return hashlib.sha256(code.encode("utf-8")).hexdigest()


def _generate_code() -> str:
    return "".join(secrets.choice("0123456789") for _ in range(CODE_LENGTH))


def send_email(to_addr: str, subject: str, body: str) -> Tuple[bool, str]:
    cfg = load_mail_config()
    if not cfg.get("configured"):
        dev = os.environ.get("AURISEARCH_MAIL_DEV", "").strip() in ("1", "true", "True")
        if dev:
            return False, "MAIL_DEV_NOT_SENT"
        return False, "邮件服务未配置。" + mail_config_help_text()

    msg = MIMEMultipart()
    msg["From"] = str(cfg.get("mail_from") or cfg.get("smtp_user"))
    msg["To"] = to_addr
    msg["Subject"] = subject
    msg.attach(MIMEText(body, "plain", "utf-8"))

    host = str(cfg["smtp_host"])
    port = int(cfg["smtp_port"])
    user = str(cfg["smtp_user"])
    password = str(cfg["smtp_password"])
    use_ssl = bool(cfg.get("use_ssl", True))

    try:
        if use_ssl:
            context = ssl.create_default_context()
            with smtplib.SMTP_SSL(host, port, context=context, timeout=30) as server:
                server.login(user, password)
                server.sendmail(msg["From"], [to_addr], msg.as_string())
        else:
            with smtplib.SMTP(host, port, timeout=30) as server:
                server.ehlo()
                server.starttls(context=ssl.create_default_context())
                server.login(user, password)
                server.sendmail(msg["From"], [to_addr], msg.as_string())
        return True, "ok"
    except Exception as e:
        return False, f"邮件发送失败：{e}"


# ---------------------------------------------------------------------------
# 数据库
# ---------------------------------------------------------------------------
def _get_conn() -> sqlite3.Connection:
    conn = sqlite3.connect(AUTH_DB_PATH, check_same_thread=False)
    conn.row_factory = sqlite3.Row
    return conn


def _migrate_users_table(cur: sqlite3.Cursor) -> None:
    cur.execute("PRAGMA table_info(users)")
    cols = {row[1] for row in cur.fetchall()}
    if "email" in cols:
        return

    cur.execute(
        """
        CREATE TABLE IF NOT EXISTS users_new (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            email TEXT NOT NULL UNIQUE COLLATE NOCASE,
            password_hash TEXT NOT NULL,
            institution TEXT NOT NULL,
            email_verified INTEGER NOT NULL DEFAULT 0,
            created_at TEXT DEFAULT (datetime('now'))
        )
        """
    )
    cur.execute("SELECT name FROM sqlite_master WHERE type='table' AND name='users'")
    if cur.fetchone():
        cur.execute("SELECT id, username, password_hash, institution, created_at FROM users")
        for row in cur.fetchall():
            uname = (row[1] or "").strip()
            if "@" in uname:
                em = normalize_email(uname)
            else:
                em = normalize_email(f"{uname}@legacy.aurisearch.local")
            cur.execute(
                """
                INSERT OR IGNORE INTO users_new
                (id, email, password_hash, institution, email_verified, created_at)
                VALUES (?, ?, ?, ?, 1, ?)
                """,
                (row[0], em, row[2], row[3], row[4]),
            )
        cur.execute("DROP TABLE users")
    cur.execute("ALTER TABLE users_new RENAME TO users")


def init_auth_db() -> None:
    conn = _get_conn()
    cur = conn.cursor()
    cur.execute(
        """
        CREATE TABLE IF NOT EXISTS users (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            email TEXT NOT NULL UNIQUE COLLATE NOCASE,
            password_hash TEXT NOT NULL,
            institution TEXT NOT NULL,
            email_verified INTEGER NOT NULL DEFAULT 0,
            created_at TEXT DEFAULT (datetime('now'))
        )
        """
    )
    _migrate_users_table(cur)
    cur.execute(
        """
        CREATE TABLE IF NOT EXISTS email_verification_codes (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            email TEXT NOT NULL COLLATE NOCASE,
            purpose TEXT NOT NULL,
            code_hash TEXT NOT NULL,
            expires_at TEXT NOT NULL,
            used INTEGER NOT NULL DEFAULT 0,
            created_at TEXT DEFAULT (datetime('now'))
        )
        """
    )
    cur.execute(
        """
        CREATE INDEX IF NOT EXISTS idx_evc_email_purpose
        ON email_verification_codes (email, purpose, used, expires_at)
        """
    )
    cur.execute(
        """
        CREATE TABLE IF NOT EXISTS user_ui_prefs (
            user_id INTEGER NOT NULL PRIMARY KEY,
            prefs_json TEXT NOT NULL,
            updated_at TEXT DEFAULT (datetime('now')),
            FOREIGN KEY (user_id) REFERENCES users(id)
        )
        """
    )
    conn.commit()
    conn.close()


def fetch_user_by_email(email: str) -> Optional[sqlite3.Row]:
    conn = _get_conn()
    cur = conn.cursor()
    cur.execute("SELECT * FROM users WHERE email = ?", (normalize_email(email),))
    row = cur.fetchone()
    conn.close()
    return row


def _invalidate_codes(cur: sqlite3.Cursor, email: str, purpose: str) -> None:
    cur.execute(
        """
        UPDATE email_verification_codes SET used = 1
        WHERE email = ? AND purpose = ? AND used = 0
        """,
        (normalize_email(email), purpose),
    )


def _store_code(email: str, purpose: str, code: str) -> None:
    expires = (datetime.utcnow() + timedelta(minutes=CODE_TTL_MINUTES)).strftime(
        "%Y-%m-%d %H:%M:%S"
    )
    conn = _get_conn()
    cur = conn.cursor()
    _invalidate_codes(cur, email, purpose)
    cur.execute(
        """
        INSERT INTO email_verification_codes (email, purpose, code_hash, expires_at)
        VALUES (?, ?, ?, ?)
        """,
        (normalize_email(email), purpose, _hash_code(code), expires),
    )
    conn.commit()
    conn.close()


def _verify_stored_code(email: str, purpose: str, code: str) -> Tuple[bool, str]:
    em = normalize_email(email)
    code = (code or "").strip()
    if not code:
        return False, "请输入验证码。"
    conn = _get_conn()
    cur = conn.cursor()
    cur.execute(
        """
        SELECT id, code_hash, expires_at FROM email_verification_codes
        WHERE email = ? AND purpose = ? AND used = 0
        ORDER BY id DESC LIMIT 1
        """,
        (em, purpose),
    )
    row = cur.fetchone()
    if not row:
        conn.close()
        return False, "验证码无效或已过期，请重新获取。"
    if datetime.utcnow() > datetime.strptime(row["expires_at"], "%Y-%m-%d %H:%M:%S"):
        conn.close()
        return False, "验证码已过期，请重新获取。"
    if not secrets.compare_digest(row["code_hash"], _hash_code(code)):
        conn.close()
        return False, "验证码错误。"
    cur.execute("UPDATE email_verification_codes SET used = 1 WHERE id = ?", (row["id"],))
    conn.commit()
    conn.close()
    return True, "ok"


def send_verification_code(email: str, purpose: str) -> Tuple[bool, str, Optional[str]]:
    """
    发送验证码。返回 (成功, 消息, 开发模式下的明文验证码)。
    purpose: register | reset_password
    """
    err = validate_email(email)
    if err:
        return False, err, None
    em = normalize_email(email)

    if purpose == PURPOSE_REGISTER:
        if fetch_user_by_email(em):
            return False, "该邮箱已注册，请直接登录或使用找回密码。", None
        subject = "AuriSearch 注册验证码"
        intro = "您正在注册 AuriSearch 账号"
    elif purpose == PURPOSE_RESET:
        if not fetch_user_by_email(em):
            return False, "该邮箱尚未注册。", None
        subject = "AuriSearch 重置密码验证码"
        intro = "您正在重置 AuriSearch 账号密码"
    else:
        return False, "无效的验证码类型。", None

    code = _generate_code()
    body = (
        f"{intro}。\n\n"
        f"验证码：{code}\n"
        f"有效期 {CODE_TTL_MINUTES} 分钟。如非本人操作请忽略此邮件。\n\n"
        "— AuriSearch"
    )
    ok, msg = send_email(em, subject, body)
    if msg == "MAIL_DEV_NOT_SENT":
        _store_code(em, purpose, code)
        return True, f"开发模式：未配置 SMTP，验证码为 {code}（{CODE_TTL_MINUTES} 分钟内有效）", code
    if not ok:
        return False, msg, None
    _store_code(em, purpose, code)
    return True, f"验证码已发送至 {em}，{CODE_TTL_MINUTES} 分钟内有效。", None


def create_user_with_email(
    email: str, password: str, institution: str, verification_code: str
) -> Tuple[bool, str]:
    err = validate_email(email)
    if err:
        return False, err
    err = validate_password_strength(password)
    if err:
        return False, err
    err = validate_institution(institution)
    if err:
        return False, err
    em = normalize_email(email)
    ok, msg = _verify_stored_code(em, PURPOSE_REGISTER, verification_code)
    if not ok:
        return False, msg
    conn = _get_conn()
    cur = conn.cursor()
    try:
        cur.execute(
            """
            INSERT INTO users (email, password_hash, institution, email_verified)
            VALUES (?, ?, ?, 1)
            """,
            (em, hash_password(password), institution.strip()),
        )
        conn.commit()
        return True, "注册成功，请使用邮箱登录。"
    except sqlite3.IntegrityError:
        return False, "该邮箱已注册。"
    finally:
        conn.close()


def verify_login(email: str, password: str) -> Tuple[Optional[int], str, Optional[str]]:
    err = validate_email(email)
    if err:
        return None, err, None
    row = fetch_user_by_email(email)
    if not row:
        return None, "邮箱或密码错误。", None
    if not int(row["email_verified"]):
        return None, "邮箱尚未完成验证，请重新注册或联系管理员。", None
    if not verify_password(password, row["password_hash"]):
        return None, "邮箱或密码错误。", None
    return int(row["id"]), "ok", normalize_email(row["email"])


def reset_password_with_code(
    email: str, verification_code: str, new_password: str
) -> Tuple[bool, str]:
    err = validate_email(email)
    if err:
        return False, err
    err = validate_password_strength(new_password)
    if err:
        return False, err
    em = normalize_email(email)
    row = fetch_user_by_email(em)
    if not row:
        return False, "该邮箱尚未注册。"
    ok, msg = _verify_stored_code(em, PURPOSE_RESET, verification_code)
    if not ok:
        return False, msg
    conn = _get_conn()
    cur = conn.cursor()
    cur.execute(
        "UPDATE users SET password_hash = ? WHERE id = ?",
        (hash_password(new_password), int(row["id"])),
    )
    conn.commit()
    conn.close()
    return True, "密码已重置，请使用新密码登录。"


def verify_user_password_by_email(email: str, password: str) -> bool:
    row = fetch_user_by_email(email)
    if not row:
        return False
    return verify_password(password, row["password_hash"])
