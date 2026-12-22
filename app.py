import streamlit as st
import pandas as pd
import json
import os
import base64
import secrets
import hashlib
import time
import random
import re
from decimal import Decimal, ROUND_HALF_UP
from datetime import datetime, timedelta
from urllib.parse import quote
import requests
import resend
from dotenv import load_dotenv
import streamlit.components.v1 as components
from supabase import create_client

load_dotenv()

def get_secret(key, default=""):
    v = os.environ.get(key)
    if v:
        return v
    try:
        val = st.secrets.get(key)
        if val is not None:
            return val
    except Exception:
        pass
    return default

resend.api_key = get_secret("RESEND_API_KEY", "")
SUPABASE_URL = get_secret("SUPABASE_URL", "")
SUPABASE_KEY = get_secret("SUPABASE_KEY", "")
YANDEX_CLIENT_ID = get_secret("YANDEX_CLIENT_ID", "")
YANDEX_CLIENT_SECRET = get_secret("YANDEX_CLIENT_SECRET", "")
YANDEX_REDIRECT_URI = get_secret("YANDEX_REDIRECT_URI", "https://namectus.onrender.com/")
ADMIN_EMAILS = [x.strip().lower() for x in get_secret("ADMIN_EMAILS", "").split(",") if x.strip()]
TESTER_EMAILS = [x.strip().lower() for x in get_secret("TESTER_EMAILS", "").split(",") if x.strip()]
TESTER_UNITS_LIMIT = int(get_secret("TESTER_UNITS_LIMIT", "5") or 5)
sb = create_client(SUPABASE_URL, SUPABASE_KEY) if SUPABASE_URL and SUPABASE_KEY else None

st.set_page_config(page_title="Namectus", layout="wide")
components.html(
    "<script>try{var d=window.parent.document;"
    "var L='" + st.session_state.get("user_language", "ru") + "';"
    "d.documentElement.setAttribute('lang',L);"
    "d.documentElement.setAttribute('translate','no');"
    "d.documentElement.classList.add('notranslate');"
    "if(d.body){d.body.setAttribute('translate','no');d.body.classList.add('notranslate');}"
    "if(!d.querySelector('meta[name=google][content=notranslate]')){var m=d.createElement('meta');m.name='google';m.content='notranslate';d.head.appendChild(m);}"
    "}catch(e){}</script>",
    height=0,
)

BETA_LIMIT = 50
BETA_DAYS = 30
BETA_UNITS_LIMIT = 5
BETA_SCANS_PER_DAY = 5
HISTORY_FILE = "action_history.json"

PERIOD_OPTIONS = {
    30: {"label": "1 месяц (30 дней)", "discount": Decimal("0.00")},
    90: {"label": "3 месяца (90 дней)", "discount": Decimal("0.02")},
    180: {"label": "6 месяцев (180 дней)", "discount": Decimal("0.05")},
    365: {"label": "12 месяцев (365 дней)", "discount": Decimal("0.07")},
    730: {"label": "24 месяца (730 дней)", "discount": Decimal("0.10")},
}
RATES_FALLBACK = {"€": Decimal("1"), "$": Decimal("1.1"), "₽": Decimal("100"), "₸": Decimal("550")}
YANDEX_OAUTH_TOKEN = "https://oauth.yandex.ru/token"
YANDEX_OAUTH_AUTH = "https://oauth.yandex.ru/authorize"
YANDEX_API = "https://api.direct.yandex.ru/json/v5/"

def get_official_rates():
    today = datetime.now().date().isoformat()
    cache = st.session_state.get("official_rates")
    if cache and cache.get("date") == today:
        return cache["rates"], cache["date"], cache["note"]
    rates = dict(RATES_FALLBACK)
    note = "резервный курс"
    ok = 0
    try:
        r = requests.get("https://www.ecb.europa.eu/stats/eurofxref/eurofxref-daily.xml", timeout=8)
        m = re.search(r"currency='USD' rate='([\d.]+)'", r.text)
        if m:
            rates["$"] = Decimal(m.group(1)); ok += 1
    except Exception:
        pass
    try:
        r = requests.get("https://nationalbank.kz/rss/get_rates.cfm?fdate=" + datetime.now().strftime("%d.%m.%Y"), timeout=8)
        m = re.search(r"<title>EUR</title>\s*<description>([\d.]+)</description>", r.text)
        if m:
            rates["₸"] = Decimal(m.group(1)); ok += 1
    except Exception:
        pass
    try:
        r = requests.get("https://www.cbr.ru/scripts/XML_daily.asp", timeout=8)
        m = re.search(r"<CharCode>EUR</CharCode>\s*<Nominal>(\d+)</Nominal>\s*<Value>([\d,]+)</Value>", r.text)
        if m:
            rates["₽"] = Decimal(m.group(2).replace(",", ".")) / Decimal(m.group(1)); ok += 1
    except Exception:
        pass
    if ok:
        note = "официальный курс (ECB / Нацбанк РК / ЦБ РФ)"
    st.session_state.official_rates = {"date": today, "rates": rates, "note": note}
    return rates, today, note

def get_tier_info(active_units_after):
    if active_units_after <= 1:
        return "1 единица", Decimal("29.00")
    if active_units_after <= 5:
        return "2-5 единиц", Decimal("25.00")
    if active_units_after <= 10:
        return "6-10 единиц", Decimal("23.00")
    if active_units_after <= 25:
        return "11-25 единиц", Decimal("20.00")
    if active_units_after <= 50:
        return "26-50 единиц", Decimal("17.00")
    return "51 и более единиц", Decimal("15.00")

def calculate_subscription(units_to_add, period_days, active_units_before=0, remaining_days=None, total_days=None, inherit_rate=None):
    if not isinstance(units_to_add, int) or units_to_add <= 0:
        raise ValueError("Количество единиц должно быть целым положительным числом.")
    if period_days not in PERIOD_OPTIONS:
        raise ValueError("Выбран некорректный период подписки.")
    active_units_before = max(0, int(active_units_before))
    active_units_after = active_units_before + units_to_add
    tier_label, tier_price = get_tier_info(active_units_after)
    rate = Decimal(inherit_rate) if inherit_rate is not None else PERIOD_OPTIONS[period_days]["discount"]
    sub_raw = Decimal(units_to_add) * tier_price * (Decimal(period_days) / Decimal(30))
    if remaining_days is not None and total_days:
        sub_raw = sub_raw * Decimal(remaining_days) / Decimal(total_days)
    subtotal = sub_raw.quantize(Decimal("1"), rounding=ROUND_HALF_UP)
    discount_amount = (subtotal * rate).quantize(Decimal("1"), rounding=ROUND_HALF_UP)
    total = subtotal - discount_amount
    return {"active_units_before": active_units_before, "units_to_add": units_to_add, "active_units_after": active_units_after, "tier_label": tier_label, "tier_price_per_month": str(tier_price), "period_days": period_days, "period_label": PERIOD_OPTIONS[period_days]["label"], "discount_percent": int(rate * 100), "discount_rate": str(rate), "subtotal": str(subtotal), "discount_amount": str(discount_amount), "total": str(total), "currency": "€", "proration_remaining": remaining_days, "proration_total": total_days, "inherit_rate": str(rate) if inherit_rate is not None else None}

def format_money(amount_str, display_cur="€", rates=None):
    rates = rates or RATES_FALLBACK
    amt = Decimal(amount_str)
    base = f"{int(amt)} €"
    if display_cur == "€" or display_cur not in rates:
        return base
    local = (amt * rates[display_cur]).quantize(Decimal("1"), rounding=ROUND_HALF_UP)
    return f"{base} ≈ {int(local):,} {display_cur}".replace(",", " ")

def local_amount(amount_str, display_cur, rates=None):
    rates = rates or RATES_FALLBACK
    if display_cur == "€" or display_cur not in rates:
        return f"{int(Decimal(amount_str))} €"
    local = (Decimal(amount_str) * rates[display_cur]).quantize(Decimal("1"), rounding=ROUND_HALF_UP)
    return f"{int(local):,} {display_cur}".replace(",", " ")

def hash_password(password):
    salt = secrets.token_hex(8)
    return f"{salt}${hashlib.sha256((salt + password).encode()).hexdigest()}"

def verify_password(password, stored):
    if not stored or "$" not in stored:
        return False
    salt, h = stored.split("$", 1)
    return hashlib.sha256((salt + password).encode()).hexdigest() == h

def render_logo(width=55):
    base_dir = os.path.dirname(os.path.abspath(__file__))
    for name in ("logo.png", "logo_new.png", os.path.join("assets", "logo.png")):
        path = os.path.join(base_dir, name)
        if os.path.exists(path):
            try:
                with open(path, "rb") as f:
                    b64 = base64.b64encode(f.read()).decode()
                st.markdown(f"<div style='background:#fff;border-radius:8px;padding:4px;width:{width+8}px;'><img src='data:image/png;base64,{b64}' style='width:{width}px;display:block;'></div>", unsafe_allow_html=True)
                return
            except Exception:
                pass
    st.markdown("<div style='background:#1b5e20;color:#fff;font-weight:700;border-radius:8px;width:48px;height:48px;display:flex;align-items:center;justify-content:center;font-size:20px;'>N</div>", unsafe_allow_html=True)

def _safe_parse(s):
    if not s:
        return None
    try:
        return datetime.fromisoformat(str(s).replace("Z", "+00:00"))
    except Exception:
        return None

def is_admin():
    return (st.session_state.get("user_email") or "").lower() in ADMIN_EMAILS

def is_tester():
    return (st.session_state.get("user_email") or "").lower() in TESTER_EMAILS

def db_log(email, action, details=""):
    if not sb:
        return
    try:
        sb.table("logs").insert({"email": email, "action": action, "details": details}).execute()
    except Exception:
        pass

def db_load_all(email):
    if not sb:
        return
    try:
        u = sb.table("users").select("*").eq("email", email).execute()
        if u.data:
            r = u.data[0]
            tariff = r.get("tariff")
            if tariff == "trial" and not r.get("trial_end"):
                tariff = None
            if is_tester():
                tariff = "tester"
            elif tariff == "tester":
                tariff = None
            st.session_state.user_tariff = tariff
            st.session_state.sub_end = _safe_parse(r.get("sub_end"))
            st.session_state.trial_end = _safe_parse(r.get("trial_end"))
            st.session_state.paid_units = TESTER_UNITS_LIMIT if tariff == "tester" else int(r.get("extra_accounts") or 0)
            st.session_state.user_currency = r.get("currency") or "€"
        p = sb.table("projects").select("*").eq("email", email).execute()
        st.session_state.projects = [{"name": x["name"], "created": datetime.now()} for x in p.data]
        a = sb.table("accounts").select("*").eq("email", email).execute()
        st.session_state.connected_accounts = [{"platform": x["platform"], "name": x["name"], "project": x.get("project", ""), "login": x.get("login", ""), "date": datetime.now()} for x in a.data]
        tk = sb.table("tokens").select("*").eq("email", email).execute()
        if tk.data:
            st.session_state.yandex_token = tk.data[0].get("yandex_token") or None
        yt = sb.table("yandex_tokens").select("*").eq("email", email).execute()
        st.session_state.yandex_tokens = {}
        for row in yt.data:
            if row.get("yandex_login") and row.get("token"):
                st.session_state.yandex_tokens[row["yandex_login"]] = row["token"]
        i = sb.table("invoices").select("*").eq("email", email).execute()
        st.session_state.invoices = [{"num": x["num"], "date": x["date"], "sum": x["sum"], "status": x.get("status", "pending"), "action": x.get("action"), "action_data": x.get("action_data") or {}, "html": x["html"]} for x in i.data]
    except Exception as e:
        print(f"Ошибка загрузки из базы: {e}")

def db_sync_all():
    if not sb or not st.session_state.get("auth_passed") or not st.session_state.get("user_email"):
        return
    try:
        email = st.session_state.user_email
        sb.table("users").upsert({"email": email, "tariff": st.session_state.get("user_tariff"), "sub_end": st.session_state.get("sub_end").isoformat() if st.session_state.get("sub_end") else None, "trial_end": st.session_state.get("trial_end").isoformat() if st.session_state.get("trial_end") else None, "extra_accounts": int(st.session_state.get("paid_units") or 0), "currency": st.session_state.get("user_currency") or "€"}).execute()
        sb.table("projects").delete().eq("email", email).execute()
        if st.session_state.projects:
            sb.table("projects").insert([{"email": email, "name": x["name"]} for x in st.session_state.projects]).execute()
        sb.table("accounts").delete().eq("email", email).execute()
        if st.session_state.connected_accounts:
            sb.table("accounts").insert([{"email": email, "platform": x["platform"], "name": x["name"], "project": x.get("project", ""), "login": x.get("login", "")} for x in st.session_state.connected_accounts]).execute()
        sb.table("invoices").delete().eq("email", email).execute()
        if st.session_state.invoices:
            sb.table("invoices").insert([{"email": email, "num": x["num"], "date": x["date"], "sum": x["sum"], "status": x.get("status", "pending"), "action": x.get("action"), "action_data": x.get("action_data", {}), "html": x["html"]} for x in st.session_state.invoices]).execute()
    except Exception as e:
        print(f"Ошибка сохранения в базу: {e}")

def create_invoice_from_order(order_snapshot, idempotency_key):
    existing = next((inv for inv in st.session_state.invoices if inv.get("action_data", {}).get("idempotency_key") == idempotency_key), None)
    if existing:
        return existing
    rechecked = calculate_subscription(int(order_snapshot["units_to_add"]), int(order_snapshot["period_days"]), int(order_snapshot["active_units_before"]), remaining_days=order_snapshot.get("proration_remaining"), total_days=order_snapshot.get("proration_total"), inherit_rate=order_snapshot.get("inherit_rate"))
    if rechecked["total"] != order_snapshot["total"]:
        raise ValueError("Тарифные условия изменились. Пересчитайте и подтвердите заказ заново.")
    num = f"INV-{datetime.now().strftime('%Y%m%d-%H%M%S')}"
    cur = st.session_state.get("user_currency", "€")
    rates, rdate, rnote = get_official_rates()
    amount_cur = (Decimal(rechecked["total"]) * rates.get(cur, Decimal("1"))).quantize(Decimal("1"), rounding=ROUND_HALF_UP)
    rf_note = ""
    if cur == "₽":
        rf_note = "<p style='font-size:12px;color:#555'>Покупателям из России: для оплаты услуг казахстанскому юридическому лицу подходят российские банки, не включённые в блокирующие санкционные списки. Сверяйте по официальным источникам: <a href='https://sanctionssearch.ofac.treas.gov/'>OFAC SDN Search</a>, <a href='https://www.sanctionsmap.eu/'>EU Sanctions Map</a>, <a href='https://www.cbr.ru/banking_sector/credit/'>реестр кредитных организаций ЦБ РФ</a>.</p>"
    note = f"Подписка NAMECTUS: {rechecked['units_to_add']} ед. (ступень {rechecked['tier_label']}, {rechecked['tier_price_per_month']} €/ед./мес), срок {rechecked['period_label']}, скидка {rechecked['discount_percent']}%"
    html = f"""<html><head><meta charset="utf-8"><title>Счёт {num}</title>
<style>body{{font-family:Arial;padding:40px;color:#222}}h1{{font-size:20px}}table{{border-collapse:collapse;width:100%}}td,th{{border:1px solid #999;padding:8px;text-align:left}}</style>
</head><body>
<h1>NAMECTUS - счёт на оплату</h1>
<p>№ {num} от {datetime.now().strftime('%d.%m.%Y')}</p>
<p>Клиент: {st.session_state.user_email}</p>
<table><tr><th>Позиция</th><th>Без скидки</th><th>Скидка</th><th>Итого</th></tr>
<tr><td>{note}</td><td>{rechecked['subtotal']} €</td><td>{rechecked['discount_amount']} € ({rechecked['discount_percent']}%)</td><td>{rechecked['total']} €</td></tr></table>
<p><b>Итого к оплате: {rechecked['total']} € (~{int(amount_cur)} {cur})</b></p>
<p style="font-size:12px;color:#555">Без НДС (упрощённый режим налогообложения). Справочный эквивалент по курсу на {rdate} ({rnote}). Оплата зачисляется в тенге (KZT) на счёт продавца по курсу банка на день зачисления.</p>
<p><b>Продавец:</b> Товарищество с ограниченной ответственностью &quot;NexserIT&quot;</p>
<p><b>БИН:</b> 261040009781</p>
<p><b>Юр. адрес:</b> 010000, Республика Казахстан, г. Астана, район Сарайшык, ж.м. Юго-Восток (правая сторона), ул. Тайказан, д. 38</p>
<p><b>Банк:</b> АО &laquo;Банк ЦентрКредит&raquo; | <b>БИК:</b> KCJBKZKX | <b>КБе:</b> 17 | <b>IBAN (KZT):</b> KZ518562203159744865</p>
<p><b>Директор:</b> Быстрицкая О.А.</p>
{rf_note}
<p>Оплата счёта означает согласие с условиями оферты (счёт-договор).</p>
</body></html>"""
    inv = {"num": num, "date": datetime.now().strftime("%d.%m.%Y"), "sum": f"{rechecked['total']} €", "html": html, "status": "pending", "action": "subscription_purchase", "action_data": {**rechecked, "idempotency_key": idempotency_key}}
    st.session_state.invoices.append(inv)
    db_log(st.session_state.user_email, "Счёт сформирован", f"{num} на {rechecked['total']} € ({rechecked['units_to_add']} ед.)")
    db_sync_all()
    return inv

def mark_invoice_awaiting(inv):
    if inv.get("status") == "pending":
        inv["status"] = "awaiting"
        db_log(st.session_state.user_email, "Клиент сообщил об оплате", inv["num"])
        db_sync_all()

def apply_invoice_payment(inv):
    if inv.get("status") == "paid":
        return
    if is_tester():
        inv["status"] = "paid"
        db_log(st.session_state.user_email, "Тестовая оплата (демо)", inv["num"])
        db_sync_all()
        return
    d = inv.get("action_data", {})
    units = int(d.get("units_to_add", 1))
    days = int(d.get("period_days", 30))
    now = datetime.now()
    sub_end = st.session_state.get("sub_end")
    if st.session_state.get("user_tariff") == "paid" and sub_end and sub_end > now:
        st.session_state.paid_units = int(st.session_state.get("paid_units", 0)) + units
    else:
        st.session_state.user_tariff = "paid"
        st.session_state.paid_units = units
        st.session_state.sub_end = now + timedelta(days=days)
    inv["status"] = "paid"
    db_log(st.session_state.user_email, "Оплата подтверждена", f"{inv['num']} (+{units} ед.)")
    db_sync_all()

def load_history():
    if os.path.exists(HISTORY_FILE):
        try:
            with open(HISTORY_FILE, "r", encoding="utf-8") as f:
                return json.load(f)
        except Exception:
            return {}
    return {}

def save_history(data):
    try:
        with open(HISTORY_FILE, "w", encoding="utf-8") as f:
            json.dump(data, f, ensure_ascii=False, indent=2)
    except Exception:
        pass

def exchange_code_for_token(code):
    try:
        r = requests.post(YANDEX_OAUTH_TOKEN, data={"grant_type": "authorization_code", "code": code, "client_id": YANDEX_CLIENT_ID, "client_secret": YANDEX_CLIENT_SECRET})
        if r.status_code == 200:
            return r.json().get("access_token")
    except Exception as e:
        st.error(f"Ошибка OAuth: {e}")
    return None

def send_verification_code(email, code):
    try:
        resend.Emails.send({"from": "NAMECTUS <no-reply@namectus.com>", "to": email, "subject": f"Код подтверждения: {code}", "html": f"<div style='font-family:Arial;padding:20px'><h2>NAMECTUS - подтверждение регистрации</h2><p>Ваш код:</p><h1 style='color:#2e7d32'>{code}</h1><p>Введите код в поле «Код из сообщения».</p></div>"})
        return True
    except Exception as e:
        print(f"Ошибка отправки письма: {e}")
        return False

def generate_verification_code():
    return str(random.randint(100000, 999999))

def get_yandex_auth_url():
    state = quote(st.session_state.get("user_email") or "")
    return f"{YANDEX_OAUTH_AUTH}?response_type=code&client_id={YANDEX_CLIENT_ID}&redirect_uri={YANDEX_REDIRECT_URI}&state={state}&force_confirm=true"

def get_yandex_switch_url():
    return "https://passport.yandex.ru/passport?mode=logout&retpath=" + quote(get_yandex_auth_url(), safe="")

def get_yandex_accounts():
    tokens = dict(st.session_state.get("yandex_tokens") or {})
    legacy = st.session_state.get("yandex_token")
    if legacy and legacy not in tokens.values():
        tokens["__legacy__"] = legacy
    if not tokens:
        st.session_state.ya_error = "Токена доступа нет."
        return []
    all_accounts, errors = {}, []
    for key, token in tokens.items():
        headers = {"Authorization": f"Bearer {token}", "Accept-Language": "ru"}
        try:
            r = requests.post(YANDEX_API + "agencyclients", headers=headers, json={"method": "get", "params": {"SelectionCriteria": {}, "FieldNames": ["Login", "ClientInfo", "ClientId", "Archived"]}})
            data = r.json()
            got = []
            if "error" not in data:
                res = data.get("result", {})
                for c in (res.get("Clients") or res.get("clients") or []):
                    if c.get("Archived") == "YES":
                        continue
                    name = c.get("ClientInfo", "") or c.get("Login", "")
                    got.append({"login": c.get("Login", ""), "name": name})
            else:
                r2 = requests.post(YANDEX_API + "clients", headers=headers, json={"method": "get", "params": {"FieldNames": ["Login", "ClientInfo"]}})
                data2 = r2.json()
                if "error" in data2:
                    errors.append(f"{key}: {data2.get('error')}")
                    continue
                res2 = data2.get("result", {})
                for c in (res2.get("Clients") or res2.get("clients") or []):
                    info = c.get("ClientInfo")
                    name = info if isinstance(info, str) else c.get("Login", "")
                    got.append({"login": c.get("Login", ""), "name": name or c.get("Login", "")})
            for acc in got:
                if acc.get("login"):
                    all_accounts[acc["login"]] = acc
        except Exception as e:
            errors.append(f"{key}: {e}")
    if not all_accounts:
        st.session_state.ya_error = "; ".join(errors) if errors else "Яндекс вернул пустой список кабинетов."
        return []
    st.session_state.ya_error = ""
    return sorted(all_accounts.values(), key=lambda x: str(x.get("name", "")).lower())

def get_campaign_url(source, campaign_id, login=""):
    if source == "yandex":
        if login:
            return f"https://direct.yandex.ru/dna/campaigns-edit?ulogin={login}&campaigns-ids={campaign_id}"
        return "https://direct.yandex.ru/registered/campaigns"
    if source == "google":
        return "https://ads.google.com/aw/campaigns"
    return "https://adsmanager.facebook.com"

def fetch_yandex_scan():
    tokens = st.session_state.get("yandex_tokens") or {}
    legacy = st.session_state.get("yandex_token")
    rows, errors = [], []
    if not tokens and not legacy:
        return pd.DataFrame(rows), ["Нет токена Яндекса: переподключите кабинет."]
    for acc in st.session_state.connected_accounts:
        if acc.get("platform") != "yandex" or not acc.get("login"):
            continue
        login = acc["login"]
        project = acc.get("project", login)
        token = tokens.get(login) or legacy
        if not token:
            errors.append(f"{login}: нет токена для этого логина")
            continue
        hdr = {"Authorization": f"Bearer {token}", "Accept-Language": "ru", "Client-Login": login, "returnMoneyInMicros": "YES"}
        try:
            r = requests.post(YANDEX_API + "campaigns", headers=hdr, json={"method": "get", "params": {"FieldNames": ["Id", "Name", "State", "Status"]}})
            cdata = r.json()
            if "error" in cdata:
                errors.append(f"{login}: {cdata.get('error')}")
                continue
            camps = cdata.get("result", {}).get("Campaigns") or cdata.get("result", {}).get("campaigns") or []
        except Exception as e:
            errors.append(f"{login}: campaigns {e}")
            continue
        if not camps:
            errors.append(f"{login}: нет кампаний")
            continue
        names = {c["Id"]: c.get("Name", "") for c in camps}
        states = {c["Id"]: c.get("State", "") for c in camps}
        try:
            body = {"method": "get", "params": {"ReportName": "namectus_scan", "ReportType": "CAMPAIGN_PERFORMANCE_REPORT", "SelectionCriteria": {}, "FieldNames": ["Date", "CampaignId", "Impressions", "Clicks", "Cost", "Conversions"], "DateRangeType": "LAST_14_DAYS", "Format": "TSV", "IncludeVAT": "NO"}}
            resp = requests.post(YANDEX_API + "reports", headers=hdr, json=body)
            tries = 0
            while resp.status_code in (201, 202) and tries < 10:
                time.sleep(int(resp.headers.get("retryIn", 5)))
                resp = requests.post(YANDEX_API + "reports", headers=hdr, json=body)
                tries += 1
            if resp.status_code != 200:
                errors.append(f"{login}: отчёт HTTP {resp.status_code}")
                continue
            lines = [ln for ln in resp.text.splitlines() if ln.strip() and not ln.startswith("#")]
            if not lines:
                errors.append(f"{login}: нет данных за 14 дней")
                continue
            fields = ["Date", "CampaignId", "Impressions", "Clicks", "Cost", "Conversions"]
            for ln in lines:
                parts = ln.split("\t")
                if len(parts) < len(fields):
                    continue
                rec = dict(zip(fields, parts))
                if not str(rec.get("Date", ""))[:4].isdigit():
                    continue
                cid = rec.get("CampaignId", "")
                rows.append({"project": project, "source": "yandex", "campaign_id": str(cid), "login": login, "campaign": names.get(int(cid), cid) if str(cid).isdigit() else cid, "date": rec.get("Date", ""), "impressions": int(float(rec.get("Impressions", 0) or 0)), "clicks": int(float(rec.get("Clicks", 0) or 0)), "cost": float(rec.get("Cost", 0) or 0) / 1_000_000, "conversions": float(rec.get("Conversions", 0) or 0), "status": states.get(int(cid), "") if str(cid).isdigit() else ""})
        except Exception as e:
            errors.append(f"{login}: отчёт {e}")
    return pd.DataFrame(rows), errors

def analyze_campaigns(df):
    from namectus_engine import NamectusEngine
    engine = NamectusEngine()
    results = []
    for (project, campaign), camp_df in df.groupby(["project", "campaign"]):
        camp_df = camp_df.copy()
        camp_df["date"] = pd.to_datetime(camp_df["date"], errors="coerce")
        camp_df = camp_df.dropna(subset=["date"]).sort_values("date").reset_index(drop=True)
        if camp_df.empty:
            continue
        total_days = camp_df["date"].nunique()
        source = camp_df["source"].iloc[0]
        campaign_id = str(camp_df["campaign_id"].iloc[0])
        status = str(camp_df["status"].iloc[0]) if "status" in camp_df.columns else "active"
        total_spent = camp_df["cost"].sum()
        total_conv = camp_df["conversions"].sum()
        total_clicks = int(camp_df["clicks"].sum())
        half = camp_df["date"].max() - pd.Timedelta(days=7)
        prev_df = camp_df[camp_df["date"] <= half]
        cur_df = camp_df[camp_df["date"] > half]
        prev_conv = prev_df["conversions"].sum()
        cur_conv = cur_df["conversions"].sum()
        prev_cpa = prev_df["cost"].sum() / prev_conv if prev_conv > 0 else 0
        cur_cpa = cur_df["cost"].sum() / cur_conv if cur_conv > 0 else 0
        prev_ctr = prev_df["clicks"].sum() / prev_df["impressions"].sum() if prev_df["impressions"].sum() > 0 else 0
        cur_ctr = cur_df["clicks"].sum() / cur_df["impressions"].sum() if cur_df["impressions"].sum() > 0 else 0
        waste = float(total_spent) if (total_conv == 0 and total_spent > 0) else 0.0
        cpa_overpay = max(0.0, cur_cpa - prev_cpa) * cur_conv if prev_cpa > 0 else 0.0
        cur_imp = cur_df["impressions"].sum()
        cur_clk = cur_df["clicks"].sum()
        cpc = cur_df["cost"].sum() / cur_clk if cur_clk > 0 else 0
        ctr_loss = max(0.0, prev_ctr - cur_ctr) * cur_imp * cpc if prev_ctr > 0 else 0.0
        overpay = round(waste + cpa_overpay + ctr_loss, 2)
        camp_login = str(camp_df["login"].iloc[0]) if "login" in camp_df.columns else ""
        base = {"label": f"{project} / {campaign}", "source": source, "campaign_id": campaign_id, "project": project, "campaign": campaign, "spend": round(float(total_spent), 2), "days": int(total_days), "overpay": overpay, "login": camp_login}
        if total_days < 7:
            results.append({**base, "status": "data_accumulation", "problem": f"Доступно только {total_days} дн. данных", "actions": ["Наблюдать"]})
            continue
        info = {"days": total_days, "spend": total_spent, "currency": "₽", "conversions": total_conv, "clicks": total_clicks, "status": status, "budget_remaining": 0, "daily_spend": total_spent / max(total_days, 1), "previous_cpa": prev_cpa, "current_cpa": cur_cpa, "previous_ctr": prev_ctr, "current_ctr": cur_ctr, "broken_links_count": 0}
        alerts = engine.check_campaign(info)
        if not alerts:
            results.append({**base, "status": "ok", "problem": "", "actions": []})
        else:
            main = alerts[0]
            sev = "critical" if main["severity"] == "critical" else "warning"
            results.append({**base, "status": sev, "problem": main["description"], "actions": ["Исправить", "Наблюдать", "Игнорировать"]})
    return results

def filter_hidden(results, history):
    now = datetime.now()
    out = []
    for res in results:
        h = history.get(res["label"])
        if h:
            if h.get("action") == "Закрыть" and h.get("session_closed"):
                continue
            if "hide_until" in h:
                try:
                    if now < datetime.strptime(h["hide_until"], "%d.%m.%Y %H:%M"):
                        continue
                except Exception:
                    pass
        out.append(res)
    return out

def last_paid_meta():
    paid = [i for i in st.session_state.invoices if i.get("status") == "paid" and i.get("action") == "subscription_purchase"]
    if not paid:
        return None
    d = paid[-1].get("action_data", {})
    return {"period_days": int(d.get("period_days", 30)), "rate": d.get("discount_rate", "0")}

def render_subscription_calculator(key_prefix="calc"):
    active_before = int(st.session_state.get("paid_units", 0)) if active_paid_period() else 0
    cur = st.session_state.get("user_currency", "€")
    rates, rdate, rnote = get_official_rates()
    st.markdown("#### 🧮 Калькулятор подписки")
    st.caption("Единица подписки - один рекламный кабинет одного проекта в одной рекламной системе.")
    if is_tester():
        st.caption("🧑‍🔬 Демонстрационный расчёт: тестировщику оплата не требуется, доступ без срока.")
    meta = last_paid_meta() if active_paid_period() else None
    mid_term = bool(meta) and active_before > 0
    remaining = total_days = None
    inherit = None
    if mid_term:
        remaining = max(0, (st.session_state.sub_end - datetime.now()).days)
        total_days = meta["period_days"]
        inherit = meta["rate"]
        st.info(f"Докупка присоединится к текущему периоду до {st.session_state.sub_end.strftime('%d.%m.%Y')}. Пропорция: оставшиеся {remaining} из {total_days} дней, скидка исходного плана.")
    col_u, col_p, col_c = st.columns([2, 2, 1])
    with col_u:
        raw_units = st.text_input("Количество единиц подписки", value="", placeholder="Введите количество", key=f"{key_prefix}_raw_units", help="Целое положительное число, от 1")
    with col_p:
        period_days = st.selectbox("Период подписки", options=list(PERIOD_OPTIONS.keys()), format_func=lambda d: PERIOD_OPTIONS[d]["label"], key=f"{key_prefix}_period")
    with col_c:
        opts = list(RATES_FALLBACK.keys())
        sel_cur = st.selectbox("Валюта", options=opts, index=opts.index(cur) if cur in opts else 0, key=f"{key_prefix}_cur")
    st.session_state.user_currency = sel_cur
    cleaned = (raw_units or "").strip()
    units_valid = cleaned.isdigit() and int(cleaned) > 0
    units_val = int(cleaned) if units_valid else 0
    if not cleaned:
        st.caption("Введите количество единиц (целое число, от 1). Сумма посчитается сама.")
    elif not units_valid:
        st.error("Нужно целое положительное число (от 1). Ноль, отрицательные, дробные и текст не принимаются.")
    confirmed_key = f"{key_prefix}_confirmed_order"
    confirmed = st.session_state.get(confirmed_key)
    if confirmed and (not units_valid or confirmed["units_to_add"] != units_val or confirmed["period_days"] != period_days or confirmed["active_units_before"] != active_before):
        st.session_state[confirmed_key] = None
        confirmed = None
    preview = calculate_subscription(units_val, period_days, active_before, remaining_days=remaining, total_days=total_days, inherit_rate=inherit) if units_valid else None
    if preview:
        big = local_amount(preview["total"], sel_cur, rates)
        eur = f"{int(Decimal(preview['total']))} €"
        sub_line = f"≈ {eur}" if sel_cur != "€" else "база счёта в евро"
        st.markdown(f"<div style='background:#14532d;border:1px solid #22c55e;border-radius:12px;padding:14px 16px;text-align:center;margin:6px 0'><div style='font-size:13px;color:#bbf7d0'>Предварительно к оплате · {preview['period_label']}</div><div style='font-size:34px;font-weight:800;color:#ffffff;line-height:1.2'>{big}</div><div style='font-size:14px;color:#bbf7d0'>{sub_line} · ступень {preview['tier_label']} · скидка {preview['discount_percent']}%</div></div>", unsafe_allow_html=True)
        with st.expander("Как посчитано (расчёт и курс)"):
            st.markdown(f"<div style='font-size:13px;line-height:1.7'>Цена единицы: {preview['tier_price_per_month']} €/мес (ступень {preview['tier_label']})<br>Срок: {preview['period_label']} = {preview['period_days']} дней = {round(preview['period_days']/30,2)} расч. месяцев по 30 дней<br>До скидки: {preview['units_to_add']} × {preview['tier_price_per_month']} × ({preview['period_days']}/30) = {preview['subtotal']} €<br>Скидка за срок {preview['discount_percent']}%: −{preview['discount_amount']} €<br>Итого: {preview['total']} €<br>Курс: {rnote} на {rdate}</div>", unsafe_allow_html=True)
    confirm_clicked = st.button("Подтвердить заказ", type="primary", disabled=not units_valid, use_container_width=True, key=f"{key_prefix}_btn_confirm")
    if confirm_clicked and preview:
        st.session_state[confirmed_key] = {**preview, "display_currency": sel_cur, "idempotency_key": secrets.token_hex(12)}
        st.rerun()
    confirmed = st.session_state.get(confirmed_key)
    if confirmed:
        with st.container(border=True):
            st.markdown("### 🧾 Итого к оплате")
            big = local_amount(confirmed["total"], sel_cur, rates)
            st.markdown(f"<div style='background:#14532d;border:1px solid #22c55e;border-radius:12px;padding:12px;text-align:center'><div style='font-size:30px;font-weight:800;color:#fff'>{big}</div><div style='font-size:13px;color:#bbf7d0'>{confirmed['units_to_add']} ед. · {confirmed['period_label']} · скидка {confirmed['discount_percent']}%</div></div>", unsafe_allow_html=True)
            st.caption(f"До скидки {confirmed['subtotal']} € − скидка {confirmed['discount_amount']} € = {confirmed['total']} €. Заказ зафиксирован; подписка активируется только после подтверждения оплаты.")
            if st.button("💳 Оплатить", type="primary", use_container_width=True, key=f"{key_prefix}_btn_pay"):
                try:
                    inv = create_invoice_from_order(confirmed, confirmed["idempotency_key"])
                    st.session_state[confirmed_key] = None
                    st.session_state.last_created_invoice = inv["num"]
                    st.session_state.show_calc_dialog = False
                    st.session_state.view_invoice = inv["num"]
                    st.rerun()
                except ValueError as err:
                    st.error(str(err))
                    st.session_state[confirmed_key] = None
    if st.session_state.get("last_created_invoice"):
        inv = next((i for i in st.session_state.invoices if i["num"] == st.session_state.last_created_invoice), None)
        if inv:
            st.success(f"✅ Счёт {inv['num']} на {inv['sum']} сформирован и сохранён в «Мои счета». Подписка активируется после подтверждения оплаты.")
            c_dl, c_pay = st.columns(2)
            with c_dl:
                st.download_button("⬇ Скачать счёт (HTML)", data=inv["html"], file_name=f"{inv['num']}.html", mime="text/html", use_container_width=True, key=f"{key_prefix}_dl_inv")
            with c_pay:
                if inv["status"] == "pending" and st.button("Я оплатил", use_container_width=True, key=f"{key_prefix}_i_paid"):
                    mark_invoice_awaiting(inv)
                    st.rerun()
                if is_admin() and inv["status"] in ("pending", "awaiting") and st.button("Подтвердить оплату (админ)", use_container_width=True, key=f"{key_prefix}_admin_paid"):
                    apply_invoice_payment(inv)
                    st.session_state.last_created_invoice = None
                    st.rerun()

LANG = {"ru": {"login": "Вход", "register": "Регистрация", "email_phone": "Email", "password": "Пароль", "login_btn": "Войти", "get_code": "Получить код", "code_from_message": "Код из сообщения", "register_btn": "Зарегистрироваться", "fill_all_fields": "Заполните все поля"}, "kz": {"login": "Кіру", "register": "Тіркелу", "email_phone": "Email", "password": "Құпия сөз", "login_btn": "Кіру", "get_code": "Код алу", "code_from_message": "Хабарламадағы код", "register_btn": "Тіркелу", "fill_all_fields": "Барлық өрістерді толтырыңыз"}, "en": {"login": "Login", "register": "Register", "email_phone": "Email", "password": "Password", "login_btn": "Log in", "get_code": "Get code", "code_from_message": "Code from message", "register_btn": "Register", "fill_all_fields": "Fill all fields"}}

def t(key):
    return LANG.get(st.session_state.get("user_language", "ru"), LANG["ru"]).get(key, key)

def render_lang_selector(key):
    idx = 0 if st.session_state.get("user_language", "ru") == "ru" else (1 if st.session_state.get("user_language") == "kz" else 2)
    lang = st.selectbox("Язык", ["🇷🇺 Русский", "🇰🇿 Қазақша", "🇬🇧 English"], index=idx, label_visibility="collapsed", key=key)
    if "Русский" in lang:
        st.session_state.user_language = "ru"
    elif "Қазақша" in lang:
        st.session_state.user_language = "kz"
    else:
        st.session_state.user_language = "en"

defaults = {"user_currency": "€", "user_language": "ru", "user_email": None, "user_tariff": None, "trial_end": None, "sub_end": None, "paid_units": 0, "connected_accounts": [], "auth_passed": False, "invoices": [], "scan_archive": [], "projects": [], "scan_results": None, "scans_today": {"date": None, "count": 0}}
for k, v in defaults.items():
    if k not in st.session_state:
        st.session_state[k] = v
if "history" not in st.session_state:
    st.session_state.history = load_history()

def get_total_units_limit():
    if st.session_state.user_tariff in ("trial", "tester"):
        return TESTER_UNITS_LIMIT if st.session_state.user_tariff == "tester" else BETA_UNITS_LIMIT
    if st.session_state.user_tariff == "paid":
        return int(st.session_state.get("paid_units", 0))
    return 0

def get_days_left():
    tariff = st.session_state.get("user_tariff")
    if tariff == "tester":
        return 9999
    end = st.session_state.get("trial_end") if tariff == "trial" else st.session_state.get("sub_end")
    if not end:
        return 0
    try:
        if isinstance(end, str):
            end = datetime.fromisoformat(end.replace("Z", "+00:00"))
        return max(0, (end.date() - datetime.now().date()).days)
    except Exception:
        return 0

def check_access():
    if st.session_state.get("user_tariff") == "tester":
        return True, "Тестировщик: доступ без срока"
    if not st.session_state.get("user_tariff"):
        return False, "Подписка не выбрана"
    days = get_days_left()
    if days <= 0:
        return False, "Срок действия подписки истёк"
    return True, f"Осталось {days} дн."

def active_paid_period():
    return st.session_state.get("user_tariff") == "paid" and st.session_state.get("sub_end") and st.session_state.sub_end > datetime.now()

def count_beta_users():
    if not sb:
        return 0
    try:
        r = sb.table("users").select("email", count="exact").eq("tariff", "trial").execute()
        return r.count or 0
    except Exception:
        return 0

query_params = st.query_params
if "code" in query_params and "yandex_token" not in st.session_state:
    token = exchange_code_for_token(query_params["code"])
    if token:
        st.session_state["yandex_token"] = token
        st.session_state.oauth_ok = True
        returned_email = query_params.get("state", "")
        if returned_email:
            st.session_state.user_email = returned_email
            st.session_state.auth_passed = True
        new_login = None
        try:
            r = requests.post(YANDEX_API + "clients", headers={"Authorization": f"Bearer {token}", "Accept-Language": "ru"}, json={"method": "get", "params": {"FieldNames": ["Login"]}})
            data = r.json()
            clients = data.get("result", {}).get("Clients") or data.get("result", {}).get("clients") or []
            if clients:
                new_login = clients[0].get("Login")
        except Exception as e:
            print(f"Не удалось узнать логин: {e}")
        if new_login and returned_email and sb:
            try:
                sb.table("yandex_tokens").upsert({"email": returned_email, "yandex_login": new_login, "token": token}).execute()
                st.session_state.setdefault("yandex_tokens", {})[new_login] = token
            except Exception as e:
                print(f"Не удалось сохранить токен: {e}")
        st.query_params.clear()
        st.rerun()
if sb and st.session_state.get("user_email") and not st.session_state.get("db_loaded"):
    db_load_all(st.session_state.user_email)
    st.session_state.db_loaded = True
if sb and st.session_state.get("auth_passed") and st.session_state.get("yandex_token") and not st.session_state.get("token_saved"):
    try:
        sb.table("tokens").upsert({"email": st.session_state.user_email, "yandex_token": st.session_state.yandex_token}).execute()
        st.session_state.token_saved = True
    except Exception as e:
        print(f"Не удалось сохранить токен: {e}")

if not st.session_state.auth_passed:
    st.markdown("<style>.block-container{padding-top:0.5rem!important;padding-bottom:1rem!important;}header[data-testid='stHeader']{display:none;}.password-hint{font-size:12px;margin-top:5px;}.check{color:#28a745;}.cross{color:#dc3545;}</style>", unsafe_allow_html=True)
    cl, ct, cg = st.columns([0.6, 3.4, 1.5])
    with cl:
        render_logo(55)
    with ct:
        st.markdown("### NAMECTUS | Контроль маркетинга V1.0")
    with cg:
        render_lang_selector("lang_login")
    st.divider()
    _, cf, _ = st.columns([1, 2, 1])
    with cf:
        tab_login, tab_reg = st.tabs([t("login"), t("register")])
        with tab_login:
            with st.form("login_form"):
                email = st.text_input(t("email_phone"), key="login_email")
                password = st.text_input(t("password"), type="password", key="login_pass")
                submitted = st.form_submit_button(t("login_btn"), type="primary", use_container_width=True)
            if submitted:
                if email and password:
                    if sb:
                        try:
                            ud = sb.table("users").select("*").eq("email", email).execute()
                            if not ud.data:
                                st.error("Пользователь не найден. Зарегистрируйтесь.")
                            elif verify_password(password, ud.data[0].get("password", "")):
                                st.session_state.user_email = email
                                st.session_state.auth_passed = True
                                st.rerun()
                            else:
                                st.error("Неверный пароль")
                        except Exception as e:
                            st.error(f"Ошибка входа: {e}")
                    else:
                        st.warning("База данных недоступна")
                else:
                    st.warning(t("fill_all_fields"))
        with tab_reg:
            if not st.session_state.get("disclaimer_accepted"):
                with st.container(border=True):
                    st.markdown("### 🔒 Как работает NAMECTUS")
                    st.markdown("Мы не меняем ваши настройки, не управляем бюджетами и не передаём данные третьим лицам. Вы предоставляете NAMECTUS права только на чтение ваших рекламных кабинетов.")
                    if st.checkbox("Я понял(а) и согласен(на)", key="disclaimer_cb"):
                        st.session_state.disclaimer_accepted = True
                        st.rerun()
                st.stop()
            reg_email = st.text_input("Email", key="reg_email_new")
            reg_pass = st.text_input(t("password"), type="password", key="reg_pass_new")
            reg_pass_confirm = st.text_input("Подтвердите пароль", type="password", key="reg_pass_confirm_new")
            has_latin = any("a" <= c <= "z" or "A" <= c <= "Z" for c in reg_pass)
            has_cyrillic = any("а" <= c.lower() <= "я" or c.lower() == "ё" for c in reg_pass)
            checks = {"length": len(reg_pass) >= 8, "upper": any("A" <= c <= "Z" for c in reg_pass), "lower": any("a" <= c <= "z" for c in reg_pass), "digit": any(c.isdigit() for c in reg_pass), "special": any(c in "!@#$%^&*()_+-=[]{}|;:,.<>?" for c in reg_pass)}
            is_strong = checks["length"] and checks["upper"] and checks["lower"] and checks["digit"] and has_latin and not has_cyrillic
            hint = "<div class='password-hint'>"
            for key, label in [("length", "Минимум 8 символов"), ("upper", "Латинская заглавная (A-Z)"), ("lower", "Латинская строчная (a-z)"), ("digit", "Цифра"), ("special", "Спецсимвол (!@#$%^&*)")]:
                hint += ("<span class='check'>✓</span> " if checks[key] else "<span class='cross'>✗</span> ") + label + "<br>"
            hint += "</div>"
            st.markdown(hint, unsafe_allow_html=True)
            if has_cyrillic:
                st.warning("⚠️ В пароле русские буквы! Переключите раскладку на английскую.")
            if st.button(t("get_code"), use_container_width=True, key="btn_get_code_new"):
                if not reg_email or not reg_pass or not reg_pass_confirm:
                    st.warning(t("fill_all_fields"))
                elif "@" not in reg_email:
                    st.error("Регистрация доступна только по email.")
                elif reg_pass != reg_pass_confirm:
                    st.error("Пароли не совпадают!")
                elif not is_strong:
                    st.error("Пароль слишком слабый! Выполните все требования выше.")
                else:
                    last = st.session_state.get("last_code_time")
                    if last and (datetime.now() - last).total_seconds() < 60:
                        st.error("⏳ Код уже отправлен. Подождите минуту перед повторным запросом.")
                    else:
                        code = generate_verification_code()
                        if send_verification_code(reg_email, code):
                            st.session_state.verification_code = code
                            st.session_state.verification_email = reg_email
                            st.session_state.last_code_time = datetime.now()
                            st.success(f"Код отправлен на {reg_email}. Проверьте почту.")
                        else:
                            st.error("Не удалось отправить код. Попробуйте позже.")
            reg_code = st.text_input(t("code_from_message"), key="reg_code_new")
            if st.button(t("register_btn"), type="primary", use_container_width=True, key="btn_reg_new"):
                if not reg_code or not reg_email or not reg_pass or not reg_pass_confirm:
                    st.warning(t("fill_all_fields"))
                elif reg_email != st.session_state.get("verification_email"):
                    st.error("Email не совпадает с тем, на который был отправлен код.")
                elif reg_code != st.session_state.get("verification_code"):
                    st.error("Неверный код! Проверьте письмо.")
                elif reg_pass != reg_pass_confirm:
                    st.error("Пароли не совпадают!")
                elif not is_strong:
                    st.error("Пароль слишком слабый!")
                else:
                    if sb:
                        try:
                            sb.table("users").upsert({"email": reg_email, "password": hash_password(reg_pass), "tariff": None, "sub_end": None, "trial_end": None, "extra_accounts": 0, "currency": "€"}).execute()
                        except Exception as e:
                            print(f"Ошибка сохранения: {e}")
                    st.session_state.user_email = reg_email
                    st.session_state.auth_passed = True
                    st.rerun()
    st.stop()

if st.session_state.user_tariff is None:
    h1, h2, h3 = st.columns([0.5, 4, 2])
    with h1:
        render_logo(50)
    with h2:
        st.markdown("### NAMECTUS | Контроль маркетинга V1.0")
    with h3:
        render_lang_selector("lang_onboard")
    st.divider()
    st.markdown(f"### 👋 Добро пожаловать, {st.session_state.user_email}!")
    st.markdown("NAMECTUS анализирует рекламные данные, выявляет значимые отклонения и формирует понятные диагностические сигналы.")
    ct, cc = st.columns([1, 1.6])
    with ct:
        with st.container(border=True):
            st.markdown("### 🧪 Бета-доступ (бесплатно)")
            st.markdown(f"- Срок: {BETA_DAYS} дней\n- Лимит: до {BETA_UNITS_LIMIT} единиц (кабинетов)\n- До {BETA_SCANS_PER_DAY} сканирований в сутки")
            if st.button("Начать бесплатный период", type="primary", use_container_width=True, key="btn_trial_start"):
                if count_beta_users() >= BETA_LIMIT:
                    st.error("Бета-набор закрыт: мест больше нет. Оформите подписку через калькулятор.")
                else:
                    st.session_state.user_tariff = "trial"
                    st.session_state.trial_end = datetime.now() + timedelta(days=BETA_DAYS)
                    db_sync_all()
                    st.rerun()
    with cc:
        with st.container(border=True):
            render_subscription_calculator(key_prefix="onboard_calc")
    st.stop()

if sb and st.session_state.get("user_email") and not st.session_state.get("db_loaded"):
    db_load_all(st.session_state.user_email)
    st.session_state.db_loaded = True

with st.sidebar:
    render_logo(55)
    with st.expander("💳 Подписка и калькулятор единиц"):
        k = st.session_state.user_tariff
        label = {"trial": "Бета-период", "tester": "Тестировщик (без срока)", "paid": f"Активно единиц: {st.session_state.paid_units}"}.get(k, "Нет подписки")
        st.caption("Текущий статус: " + label)
        if st.button("🧮 Открыть калькулятор подписки", use_container_width=True, key="sb_open_calc"):
            st.session_state.show_calc_dialog = True
            st.session_state.show_yandex_dialog = False
    with st.expander(f"📂 Проекты - {len(st.session_state.projects)}"):
        if st.session_state.projects:
            for p in sorted(st.session_state.projects, key=lambda x: x["name"]):
                sources = [a for a in st.session_state.connected_accounts if a.get("project") == p["name"]]
                with st.expander(f"{p['name']} • единиц: {len(sources)}"):
                    if sources:
                        labels = {"yandex": "🔴 Яндекс.Директ", "google": "🔵 Google Ads", "meta": "🔷 Meta Ads"}
                        for a in sources:
                            st.caption(f"{labels.get(a['platform'], a['platform'])} ({a.get('login', '')})")
                    else:
                        st.caption("Кабинеты не подключены.")
        else:
            st.caption("Пока нет проектов.")
    with st.expander("🧾 Мои счета"):
        unpaid = [i for i in st.session_state.invoices if i.get("status") in ("pending", "awaiting")]
        paid = [i for i in st.session_state.invoices if i.get("status") == "paid"]
        st.markdown("Ожидают оплаты:")
        if unpaid:
            for idx, inv in enumerate(reversed(unpaid)):
                tag = "⏳" if inv["status"] == "pending" else "🕓"
                if st.button(f"{tag} {inv['num']} • {inv['date']} • {inv['sum']}", use_container_width=True, key=f"inv_row_{idx}_{inv['num']}"):
                    st.session_state.view_invoice = inv["num"]
        else:
            st.caption("Нет неоплаченных счетов.")
        if paid:
            st.divider()
            st.markdown("Оплаченные:")
            for inv in reversed(paid):
                st.caption(f"✅ {inv['num']} • {inv['date']} • {inv['sum']}")
        if st.session_state.get("view_invoice"):
            inv = next((i for i in st.session_state.invoices if i["num"] == st.session_state.view_invoice), None)
            if inv:
                st.divider()
                st.caption(f"Счёт: {inv['num']} • Итого: {inv['sum']} • Статус: {inv['status']}")
                c1, c2 = st.columns(2)
                with c1:
                    st.download_button("⬇ Скачать", data=inv["html"], file_name=f"{inv['num']}.html", mime="text/html", key="sb_dl_view")
                with c2:
                    if inv["status"] == "pending" and st.button("Я оплатил", key="sb_i_paid"):
                        mark_invoice_awaiting(inv)
                        st.rerun()
                    if is_admin() and inv["status"] in ("pending", "awaiting") and st.button("Подтвердить оплату", key="sb_admin_paid"):
                        apply_invoice_payment(inv)
                        st.session_state.view_invoice = None
                        st.rerun()
                if st.button("Закрыть", key="sb_close_view"):
                    st.session_state.view_invoice = None
                    st.rerun()
    with st.expander("📊 Архив сканирований"):
        if st.session_state.scan_archive:
            for r in sorted(st.session_state.scan_archive, key=lambda x: x["date"], reverse=True):
                st.caption(f"📄 {r['date'].strftime('%d.%m.%Y %H:%M')} - сигналов: {r.get('errors', 0)}")
        else:
            st.caption("История проверок появится после запуска сканирования.")

@st.dialog("🧮 Калькулятор подписки NAMECTUS")
def show_calculator_dialog():
    render_subscription_calculator(key_prefix="modal_calc")
    if st.button("✖ Закрыть окно", key="close_calc_dlg"):
        st.session_state.show_calc_dialog = False
        st.rerun()

if st.session_state.get("show_calc_dialog") and not st.session_state.get("show_yandex_dialog"):
    show_calculator_dialog()

st.markdown("<style>h3,h4{margin-top:0.3rem!important;margin-bottom:0.3rem!important;}hr{margin:0.5rem 0!important;}div[data-testid='stButton'] button[kind='primary']{background-color:#2e7d32!important;color:#fff!important;}</style>", unsafe_allow_html=True)
h1, h2, h3 = st.columns([0.5, 4, 2])
with h1:
    render_logo(50)
with h2:
    st.markdown("### NAMECTUS | Контроль маркетинга V1.0")
with h3:
    render_lang_selector("lang_work")
st.divider()

current_units = len(st.session_state.connected_accounts)
total_units_limit = get_total_units_limit()
days = get_days_left()
i1, i2, i3 = st.columns([2.5, 2, 1.5])
with i1:
    st.markdown(f"**{st.session_state.user_email}**")
with i2:
    if st.session_state.user_tariff == "trial":
        st.markdown(f"🧪 Бета-доступ • Единиц: {current_units} из {total_units_limit}")
    elif st.session_state.user_tariff == "tester":
        st.markdown(f"🧑‍🔬 Тестировщик • Единиц: {current_units} из {total_units_limit}")
    else:
        st.markdown(f"💎 Подписка • Единиц: {current_units} из {total_units_limit}")
with i3:
    if st.session_state.user_tariff == "tester":
        st.markdown("⏳ Без срока")
    else:
        st.markdown(f"⏳ Осталось: {days} дн.")
if st.session_state.user_tariff == "trial" and 0 < days <= 3:
    st.warning(f"⏳ Пробный период закончится через {days} дн. Откройте калькулятор в боковой панели, чтобы оформить доступ.")
st.divider()

if current_units > 0:
    if st.session_state.pop("just_connected", False):
        st.success("✅ Рекламный кабинет подключён! Нажмите «Сканировать» для проверки кампаний.")
    if st.button("🔍 Сканировать", type="primary", key="btn_scan_main"):
        has_access, msg = check_access()
        today = datetime.now().date()
        if st.session_state.scans_today.get("date") != today:
            st.session_state.scans_today = {"date": today, "count": 0}
        if not has_access:
            st.error(f"⏳ {msg}. Оформите или продлите подписку через калькулятор в боковой панели.")
        elif st.session_state.user_tariff == "trial" and st.session_state.scans_today["count"] >= BETA_SCANS_PER_DAY:
            st.error(f"⏳ Лимит сканов на сегодня исчерпан ({BETA_SCANS_PER_DAY} в сутки). Завтра лимит обновится.")
        else:
            with st.spinner("🔄 Читаем данные подключённых кабинетов..."):
                try:
                    df, scan_errors = fetch_yandex_scan()
                    if df.empty:
                        st.warning("Из кабинетов пока нет данных. " + ("; ".join(scan_errors) if scan_errors else ""))
                    else:
                        results = filter_hidden(analyze_campaigns(df), st.session_state.history)
                        st.session_state.scan_results = results
                        if scan_errors:
                            st.caption("Часть кабинетов не читается: " + "; ".join(scan_errors))
                        crit = [r for r in results if r["status"] == "critical"]
                        warn = [r for r in results if r["status"] == "warning"]
                        drain = sum(r.get("overpay", 0) for r in results if r["status"] in ("critical", "warning"))
                        hours = len(results) * 15 / 60
                        summary = {"cabs": int(df["project"].nunique()), "errors": len(crit) + len(warn), "critical": len(crit), "warning": len(warn), "drain": round(drain, 2), "hours": int(hours), "minutes": int(round((hours - int(hours)) * 60))}
                        st.session_state.scan_summary = summary
                        st.session_state.scan_archive.append({"date": datetime.now(), "errors": summary["errors"]})
                        db_log(st.session_state.user_email, "Сканирование", f"результатов: {len(results)}")
                        st.session_state.scans_today["count"] += 1
                        st.rerun()
                except Exception as e:
                    st.error(f"Ошибка сканирования: {e}")
else:
    st.info("Подключите хотя бы один рекламный кабинет (единицу подписки), чтобы начать сканирование.")

if st.session_state.get("scan_results") is not None:
    results = st.session_state.scan_results
    s = st.session_state.get("scan_summary", {})
    problems = filter_hidden([r for r in results if r["status"] in ("critical", "warning")], st.session_state.history)
    if s:
        st.caption(f"✅ Проверено проектов: {s.get('cabs', 0)} • 🎯 Сигналов: {s.get('errors', 0)} • 💸 Потенциальный перерасход: {s.get('drain', 0)} ₽ • ⏳ Сэкономлено: {s.get('hours', 0)} ч {s.get('minutes', 0)} мин")
    if not problems:
        st.success("✅ Отклонений не найдено: все проверенные кампании в норме.")
    else:
        for p in sorted(set(r["project"] for r in problems)):
            pr = [r for r in problems if r["project"] == p]
            crit = len([r for r in pr if r["status"] == "critical"])
            head = f"📂 {p} - сигналов: {len(pr)}" + (f", критичных: {crit}" if crit else "")
            with st.expander(head):
                for r in sorted(pr, key=lambda x: (x["status"] != "critical", x["campaign"])):
                    icon = "🔴" if r["status"] == "critical" else "🟡"
                    with st.expander(f"{icon} {r['campaign']} - {r['problem']}"):
                        st.markdown(f"Период: последние {r.get('days', 14)} дн. • Расход: {r.get('spend', 0)} ₽")
                        st.markdown("Что проверить:\n• Формы заявки на сайте\n• Поисковые запросы\n• Объявления и креативы")
                        url = get_campaign_url(r["source"], r["campaign_id"], r.get("login", ""))
                        st.markdown(f"🔗 [Открыть кампанию в кабинете]({url})")
                        c1, c2, c3 = st.columns(3)
                        with c1:
                            if st.button("✅ Наблюдать", key=f"watch_{r['label']}"):
                                st.session_state.history[r["label"]] = {"action": "Наблюдать", "date": datetime.now().strftime("%d.%m.%Y %H:%M")}
                                save_history(st.session_state.history)
                                st.rerun()
                        with c2:
                            if st.button("⏸ Игнорировать 24 ч", key=f"ignore_{r['label']}"):
                                hu = datetime.now() + timedelta(hours=24)
                                st.session_state.history[r["label"]] = {"action": "Игнорировать", "date": datetime.now().strftime("%d.%m.%Y %H:%M"), "hide_until": hu.strftime("%d.%m.%Y %H:%M")}
                                save_history(st.session_state.history)
                                st.rerun()
                        with c3:
                            if st.button("🗑 Закрыть", key=f"close_{r['label']}"):
                                st.session_state.history[r["label"]] = {"action": "Закрыть", "date": datetime.now().strftime("%d.%m.%Y %H:%M"), "session_closed": True}
                                save_history(st.session_state.history)
                                st.rerun()
st.divider()
if st.session_state.get("view_invoice"):
    _inv = next((i for i in st.session_state.invoices if i["num"] == st.session_state.view_invoice), None)
    if _inv:
        with st.container(border=True):
            st.markdown(f"### 🧾 Счёт {_inv['num']}")
            st.caption(f"{_inv['date']} • {_inv['sum']} • статус: {_inv['status']}")
            st.download_button("⬇ Скачать счёт (HTML)", data=_inv["html"], file_name=f"{_inv['num']}.html", mime="text/html", key="main_dl_inv")
            c1, c2 = st.columns(2)
            with c1:
                if _inv["status"] == "pending" and st.button("Я оплатил", key="main_i_paid"):
                    mark_invoice_awaiting(_inv)
                    st.rerun()
            with c2:
                if is_admin() and _inv["status"] in ("pending", "awaiting") and st.button("Подтвердить оплату", key="main_admin_paid"):
                    apply_invoice_payment(_inv)
                    st.session_state.view_invoice = None
                    st.rerun()
            if st.button("Закрыть счёт", key="main_close_inv"):
                st.session_state.view_invoice = None
                st.rerun()
        st.divider()

st.markdown("#### Подключить рекламный кабинет")
cy, cg, cm = st.columns(3)
with cy:
    st.markdown("**🔴 Яндекс.Директ**")
    if st.button("Подключить Яндекс", use_container_width=True, key="btn_yandex"):
        if total_units_limit <= 0:
            st.error("💳 У вас пока нет активных единиц подписки. Откройте калькулятор в боковой панели.")
        elif current_units >= total_units_limit:
            st.session_state.show_calc_dialog = True
            st.session_state.show_yandex_dialog = False
        elif not st.session_state.get("yandex_token") and not st.session_state.get("yandex_tokens"):
            st.session_state.ask_yandex_login = True
        else:
            st.session_state.show_yandex_dialog = True
            st.session_state.show_calc_dialog = False
    if st.session_state.get("ask_yandex_login"):
        st.markdown(f'<a href="{get_yandex_auth_url()}" style="color:#90caf9;font-weight:bold;">🔐 Войти в Яндекс.Директ и разрешить чтение</a>', unsafe_allow_html=True)
    if st.session_state.get("oauth_ok"):
        st.session_state.oauth_ok = False
        st.session_state.show_yandex_dialog = True
        st.session_state.show_calc_dialog = False
with cg:
    st.markdown("**🔵 Google Ads**")
    st.button("Скоро", use_container_width=True, disabled=True, key="btn_soon_g")
with cm:
    st.markdown("**🔷 Meta Ads**")
    st.button("Скоро", use_container_width=True, disabled=True, key="btn_soon_m")

@st.dialog("🔴 Подключение Яндекс.Директ")
def show_yandex_dialog():
    if st.button("✖ Закрыть окно", key="close_ydx"):
        st.session_state.show_yandex_dialog = False
        st.session_state.ya_accounts = None
        st.rerun()
    st.caption("Шаг 1. Выберите рекламные кабинеты (1 кабинет в проекте = 1 единица подписки). Агентский логин открывает список клиентских кабинетов; каждый подключённый кабинет = одна единица.")
    st.markdown(f'<a href="{get_yandex_auth_url()}" style="color:#1a73e8;font-weight:bold;">🔑 Подключить текущую учётную запись Яндекс</a>', unsafe_allow_html=True)
    st.markdown(f'<a href="{get_yandex_switch_url()}" style="color:#1a73e8;font-weight:bold;">➕ Войти под другим логином Яндекса</a>', unsafe_allow_html=True)
    st.caption("Первая ссылка подключает аккаунт, в который ты уже вошла в Яндексе. Вторая открывает вход Яндекса: войди под другим логином, и после возврата здесь появятся кабинеты нового логина.")
    if not st.session_state.get("ya_accounts"):
        with st.spinner("Получаем список кабинетов из Яндекса..."):
            st.session_state.ya_accounts = get_yandex_accounts()
    accounts = st.session_state.ya_accounts
    if not accounts:
        st.warning(f"Яндекс не вернул список кабинетов. {st.session_state.get('ya_error', '') or 'Проверьте права приложения на oauth.yandex.ru.'}")
        return
    already = {a.get("login") for a in st.session_state.connected_accounts if a.get("platform") == "yandex"}
    options = {f"{a['login']} - {a['name']}": a for a in accounts if a.get("login") not in already}
    if not options:
        st.info("Все кабинеты этой учётной записи уже подключены. Войдите в другую учётную запись Яндекс ссылкой выше, чтобы добавить ещё единицы.")
        return
    picked = st.multiselect("Кабинеты", list(options.keys()), placeholder="Выберите кабинеты")
    st.caption("Шаг 2. Укажите проект для выбранных кабинетов:")
    if st.session_state.projects:
        mode = st.radio("Проект", ["Создать новый", "Выбрать существующий"], horizontal=True)
        project_name = st.selectbox("Существующий проект", [p["name"] for p in st.session_state.projects]) if mode == "Выбрать существующий" else st.text_input("Название нового проекта", placeholder="Например: Магазин цветов")
    else:
        project_name = st.text_input("Название проекта", placeholder="Например: Магазин цветов")
    if st.button("✅ Подключить выбранные", type="primary", use_container_width=True):
        if not picked:
            st.error("Выберите хотя бы один кабинет.")
            return
        if not project_name or not project_name.strip():
            st.error("Введите название проекта.")
            return
        slots = total_units_limit - len(st.session_state.connected_accounts)
        if len(picked) > slots:
            st.error(f"Недостаточно свободных единиц: выбрано {len(picked)}, доступно {max(0, slots)}. Докупите единицы в калькуляторе.")
            return
        pname = project_name.strip()
        if not any(p["name"] == pname for p in st.session_state.projects):
            st.session_state.projects.append({"name": pname, "created": datetime.now()})
        for key in picked:
            a = options[key]
            st.session_state.connected_accounts.append({"platform": "yandex", "name": f"Яндекс.Директ • {a['login']}", "project": pname, "login": a["login"], "date": datetime.now()})
        st.session_state.show_yandex_dialog = False
        st.session_state.just_connected = True
        db_log(st.session_state.user_email, "Подключены кабинеты", f"{len(picked)} → {pname}")
        db_sync_all()
        st.rerun()

if st.session_state.get("show_yandex_dialog") and not st.session_state.get("show_calc_dialog"):
    show_yandex_dialog()
st.divider()
st.markdown(f"🔌 Активных единиц подписки: {current_units} из {total_units_limit} • 📂 Проектов: {len(st.session_state.projects)}")
st.progress(min(current_units / total_units_limit, 1.0) if total_units_limit > 0 else 0)
db_sync_all()