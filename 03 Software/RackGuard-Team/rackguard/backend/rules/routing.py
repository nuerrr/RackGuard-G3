# routing.py - who gets which alert (Scope doc Section 6.5), severities, escalation, Arabic/English text,
#              daily summary and monthly KPI report text. Pure functions: no network, easy to test.
import os
from datetime import timedelta

CRITICAL, WARNING, INFO = "critical", "warning", "info"

# Keep mobile mode changes on the same role policy as /mode.
COOLING_ROLES = {"full": frozenset(("NOC", "NOC_LEAD", "HVAC")),
                 "smart": frozenset(("NOC_LEAD", "HVAC"))}
COOLING_TOPIC = "datacenter/central/mobile-cooling"
COOLING_FRESH_S = 15
COOLING_TIMEOUT_S = 60

# Roles, grouped as in a real data center: Operations (NOC, shift lead), Critical Facilities (HVAC, electrical),
# IT Infrastructure (rack technician, network, capacity = SYSADMIN), Physical Security, Management.
# Each one is a Telegram chat (a person or a group) set in the environment as TG_CHAT_<ROLE>.
# A role without its own chat falls back to the NOC chat (TELEGRAM_CHAT_ID), so a demo with one chat
# still receives everything, labelled with the role it was meant for.
ROLES = {
    "NOC": "NOC operations",
    "NOC_LEAD": "NOC shift lead",
    "HVAC": "Facilities (HVAC)",
    "ELEC": "Facilities (electrical)",
    "TECH": "Rack technician",
    "NETWORK": "Network team",
    "SECURITY": "Security",
    "SYSADMIN": "IT infrastructure (capacity)",
    "MANAGER": "Data center manager",
}
ROLES_AR = {
    "NOC": "غرفة العمليات", "NOC_LEAD": "مشرف الوردية", "HVAC": "التكييف", "ELEC": "الكهرباء",
    "TECH": "فني الراكات", "NETWORK": "فريق الشبكات", "SECURITY": "الأمن", "SYSADMIN": "البنية التحتية (السعة)",
    "MANAGER": "مدير الداتا سنتر",
}

# Alert types, as in the routing table of Section 6.5:
# severity, primary roles, secondary roles, escalate after (s, None = never), escalate to role, English title, Arabic title
TYPES = {
    "rack_hot":      (CRITICAL, ("NOC",), ("HVAC", "TECH"), 5 * 60, "NOC_LEAD",
                      "Rack overheating", "ارتفاع حرارة الراك"),
    "rack_hotspot":  (WARNING, ("NOC",), ("HVAC",), 15 * 60, "HVAC",
                      "Rack hotspot", "نقطة ساخنة في الراك"),
    "ac_failed":     (CRITICAL, ("NOC",), ("HVAC",), 5 * 60, "HVAC",
                      "Cooling unit failed", "عطل في وحدة التكييف"),
    "no_cooling":    (CRITICAL, ("NOC", "HVAC"), ("MANAGER",), 2 * 60, "MANAGER",
                      "No cooling", "لا يوجد تبريد"),
    "room_hot":      (WARNING, ("HVAC",), ("NOC",), 30 * 60, "NOC_LEAD",
                      "Data hall temperature high", "حرارة القاعة مرتفعة"),
    "room_humid":    (WARNING, ("HVAC",), ("NOC",), 30 * 60, "NOC_LEAD",
                      "Room humidity high", "رطوبة القاعة مرتفعة"),
    "mains":         (CRITICAL, ("NOC", "ELEC"), ("MANAGER",), 2 * 60, "MANAGER",
                      "Mains failure", "انقطاع الكهرباء العمومية"),
    "rack_power":    (WARNING, ("ELEC",), ("NOC",), 30 * 60, "ELEC",
                      "Rack near its supply limit", "الراك قريب من حد القدرة"),
    "fan":           (WARNING, ("TECH",), ("NOC",), 30 * 60, "NOC_LEAD",
                      "Rack fan or sensor fault", "عطل مروحة أو حساس في الراك"),
    "node":          (WARNING, ("NETWORK",), ("NOC",), 15 * 60, "NETWORK",
                      "Node offline or clock wrong", "جهاز غير متصل أو ساعته خطأ"),
    "door_out":      (WARNING, ("SECURITY",), ("NOC",), 10 * 60, "NOC_LEAD",
                      "Door opened out of hours", "فتح باب خارج مواعيد العمل"),
    "door_open":     (WARNING, ("TECH",), ("NOC",), 10 * 60, "NOC_LEAD",
                      "Rack door left open", "باب الراك مفتوح لفترة طويلة"),
    "door_event":    (INFO, ("SECURITY",), (), None, None,
                      "Door opened", "فتح باب"),
    "underutilised": (INFO, ("SYSADMIN",), (), None, None,
                      "Rack looks underutilised", "راك يبدو قليل الاستخدام"),
    "forecast":      (WARNING, ("NOC",), ("HVAC",), None, None,
                      "Early warning (forecast)", "إنذار مبكر (توقع)"),
    "report":        (INFO, ("MANAGER",), ("NOC",), None, None,
                      "Report", "تقرير"),
}
SEVERITY_AR = {CRITICAL: "حرج", WARNING: "تحذير", INFO: "معلومة"}
ACTION_AR = {
    "rack_hot": "افحص تدفق الهواء عند الراك والتكييف فوراً.",
    "rack_hotspot": "افحص الفتحات المسدودة وتدفق الهواء.",
    "ac_failed": "تحقّق من تشغيل الوحدة الاحتياطية. أصلح الوحدة المعطّلة ثم أعد الاختبار.",
    "no_cooling": "افحص وحدتي التكييف فوراً وشغّل التهوية الاحتياطية.",
    "room_humid": "افحص التكييف وصرف المياه وإغلاق الباب.",
    "room_hot": "افحص تهوية القاعة.",
    "mains": "تم تقليل الأحمال غير الحرجة إلى 30%. افحص مصدر الكهرباء.",
    "rack_power": "لا تضف أحمالاً على هذا الراك.",
    "fan": "افحص المروحة أو الحساس.",
    "node": "افحص تغذية الجهاز والواي فاي.",
    "door_out": "تحقق من صلاحية الدخول.",
    "door_open": "أغلق الباب لاستعادة تدفق الهواء.",
    "door_event": "",
    "underutilised": "راجع استخدام المعالج والشبكة قبل إيقاف أي شيء.",
    "forecast": "تصرّف قبل الوصول للحد.",
    "report": "",
}


def alert_type(key, out_of_hours=False):
    """Map a rules.py alert key (e.g. 'rack_02:hot', 'power:ac1_failed') to an alert type."""
    node, _, rule = key.partition(":")
    if rule in ("hot", "degraded"):
        return "room_hot" if node == "room" else "rack_hot"
    if rule == "humid":
        return "room_humid"
    if rule == "hotspot":
        return "rack_hotspot"
    if rule.endswith("_failed"):
        return "ac_failed"
    if rule in ("ac_off", "ac_nocool"):
        return "no_cooling"
    if rule == "mains":
        return "mains"
    if rule == "power":
        return "rack_power"
    if rule in ("fan", "sound", "sensor"):
        return "fan"
    if rule in ("offline", "clock"):
        return "node"
    if rule in ("door_front", "door_rear", "door_open"):
        return "door_out" if out_of_hours else "door_event"
    if rule == "door":
        return "door_open"
    if rule == "idle":
        return "underutilised"
    if rule.startswith("predict"):
        return "forecast"
    return "fan" if node.startswith("rack_") else "node"


def severity(kind):
    return TYPES[kind][0]


def recipients(kind):
    """Roles that get the alert when it starts: primary first, then secondary."""
    _, primary, secondary, *_ = TYPES[kind]
    return tuple(dict.fromkeys(primary + secondary))


def escalation(kind):
    """(seconds, role) or (None, None)."""
    return TYPES[kind][3], TYPES[kind][4]


def out_of_hours(when, start=8, end=18, workdays=(6, 0, 1, 2, 3)):
    """Egyptian working week Sunday-Thursday (Python weekday: Mon=0 ... Sun=6), 08:00-18:00."""
    return when.weekday() not in workdays or not start <= when.hour < end


def chat_table(env=None):
    """role -> chat id. Missing roles fall back to the NOC chat."""
    env = os.environ if env is None else env
    noc = env.get("TG_CHAT_NOC") or env.get("TELEGRAM_CHAT_ID", "")
    table = {}
    for role in ROLES:
        table[role] = (env.get(f"TG_CHAT_{role}") or noc) if role != "NOC" else noc
    return table


def chat_language(role, env=None):
    env = os.environ if env is None else env
    lang = (env.get(f"TG_LANG_{role}") or env.get("ALERT_LANG", "en")).lower()
    return lang if lang in ("en", "ar", "both") else "en"


def deliveries(roles, chats, langs):
    """One message per chat, even if several roles share a chat: [(chat, [roles], language)]."""
    out = {}
    for role in roles:
        chat = chats.get(role)
        if not chat:
            continue
        entry = out.setdefault(chat, [[], langs.get(role, "en")])
        entry[0].append(role)
        if entry[1] != langs.get(role, "en"):
            entry[1] = "both"
    return [(chat, r, lang) for chat, (r, lang) in out.items()]


def compose(kind, text, roles, lang, prefix=""):
    """Alert text for one chat. 'prefix' is e.g. 'ESCALATION'."""
    sev = severity(kind)
    title, title_ar = TYPES[kind][5], TYPES[kind][6]
    roles_en = ", ".join(ROLES[r] for r in roles)
    roles_ar = "، ".join(ROLES_AR[r] for r in roles)
    head = f"{prefix + ' · ' if prefix else ''}{sev.upper()} · {title}"
    english = f"{head}\n{text}\nFor: {roles_en}"
    arabic = (f"{'تصعيد · ' if prefix else ''}{SEVERITY_AR[sev]} · {title_ar}\n"
              f"{ACTION_AR.get(kind, '')}\nإلى: {roles_ar}").replace("\n\n", "\n")
    if lang == "ar":
        return arabic + "\n—\n" + text          # Arabic first; the English detail keeps the exact numbers
    if lang == "both":
        return english + "\n—\n" + arabic
    return english


# ---------- reports ----------

def fmt_duration(seconds):
    if seconds is None:
        return "n/a"
    seconds = int(round(seconds))
    if seconds < 60:
        return f"{seconds} s"
    if seconds < 3600:
        return f"{seconds // 60} min {seconds % 60:02d} s"
    return f"{seconds // 3600} h {seconds % 3600 // 60:02d} min"


def incident_stats(incidents):
    """incidents: list of dicts with severity, response_s (None if never acknowledged), duration_s."""
    by_sev = {CRITICAL: 0, WARNING: 0, INFO: 0}
    for i in incidents:
        by_sev[i.get("severity", WARNING)] = by_sev.get(i.get("severity", WARNING), 0) + 1
    ringing = [i for i in incidents if i.get("severity") in (CRITICAL, WARNING)]
    acked = [i["response_s"] for i in ringing if i.get("response_s") is not None]
    repair = [i["duration_s"] for i in ringing if i.get("duration_s") is not None]
    return dict(
        total=len(ringing), by_severity=by_sev,
        acked_pct=100 * len(acked) / len(ringing) if ringing else None,
        mtta_s=sum(acked) / len(acked) if acked else None,
        mttr_s=sum(repair) / len(repair) if repair else None,
        escalated=sum(1 for i in ringing if i.get("escalated")),
    )


def daily_summary_text(day_label, yesterday, tariff, incidents, active, info_items, service_items):
    """yesterday: energy totals of the previous day (it_wh, cooling_wh, cost fields, ac run hours)."""
    lines = [f"RackGuard daily summary · {day_label}"]
    s = incident_stats(incidents)
    lines.append(f"Incidents (last 24 h): {s['total']} "
                 f"({s['by_severity'][CRITICAL]} critical, {s['by_severity'][WARNING]} warning)"
                 + (f", {s['escalated']} escalated" if s["escalated"] else ""))
    if s["mtta_s"] is not None:
        lines.append(f"Mean time to acknowledge: {fmt_duration(s['mtta_s'])} · mean time to resolve: {fmt_duration(s['mttr_s'])}")
    for i in incidents[-8:]:
        lines.append(f"  {i['start']} {i['severity'][0].upper()} {i['text'][:90]}"
                     + (f" (ack {i['by']} after {fmt_duration(i['response_s'])})" if i.get("by") else ""))
    lines.append("Active now: " + (", ".join(active) if active else "none"))
    if yesterday and yesterday.get("it_wh", 0) > 0:
        it, cool = yesterday["it_wh"], yesterday["cooling_wh"]
        line = f"Yesterday: IT {it:.1f} Wh, cooling {cool:.1f} Wh, model energy ratio {(it + cool) / it:.2f}"
        if tariff > 0:
            line += f", cooling cost {cool * tariff / 1000:.3f} EGP"
        if yesterday.get("baseline_wh", 0) > 0 and tariff > 0:
            line += f", saved {(yesterday['baseline_wh'] - yesterday['comparison_cooling_wh']) * tariff / 1000:+.3f} EGP"
        lines.append(line)
        lines.append(f"AC run hours yesterday: AC 1 {yesterday.get('ac1_runtime_h', 0):.1f} h, "
                     f"AC 2 {yesterday.get('ac2_runtime_h', 0):.1f} h")
    if service_items:
        lines.append("To service: " + "; ".join(service_items))
    if info_items:
        lines.append("For review (info): " + "; ".join(info_items))
    return "\n".join(lines)


def kpi_text(label, k, tariff):
    """k: dict from rules.month_kpis(). Missing values print as n/a."""
    def v(name, fmt):
        x = k.get(name)
        return fmt.format(x) if isinstance(x, (int, float)) else "n/a"
    s = k.get("incidents") or incident_stats([])
    lines = [f"RackGuard monthly KPI report · {label}",
             f"Measured coverage: {v('coverage_h', '{:.1f}')} h of operation",
             f"Energy: IT {v('it_wh', '{:.1f}')} Wh, cooling {v('cooling_wh', '{:.1f}')} Wh",
             f"Model energy ratio (PUE-style): {v('ratio', '{:.2f}')}"]
    if tariff > 0:
        lines.append(f"Cooling cost: {v('cooling_cost_egp', '{:.2f}')} EGP · total {v('cost_egp', '{:.2f}')} EGP")
        lines.append(f"Cooling savings vs fixed-high: {v('saved_egp', '{:+.2f}')} EGP ({v('saved_pct', '{:+.1f}')} %)")
    else:
        lines.append("Cooling cost: set PRICE_PER_KWH to report EGP")
    lines += [
        f"Time with every rack inlet at or below 27 °C: {v('in_range_pct', '{:.1f}')} %",
        f"Hottest rack inlet: {v('max_inlet_c', '{:.1f}')} °C",
        "Availability: " + (", ".join(f"{n} {p:.1f} %" for n, p in sorted((k.get('availability') or {}).items())) or "n/a"),
        f"Incidents: {s['total']} ({s['by_severity'][CRITICAL]} critical, {s['by_severity'][WARNING]} warning), "
        f"{s['escalated']} escalated",
        f"Acknowledged: {('{:.0f} %'.format(s['acked_pct'])) if s['acked_pct'] is not None else 'n/a'} · "
        f"mean time to acknowledge {fmt_duration(s['mtta_s'])} · mean time to resolve {fmt_duration(s['mttr_s'])}",
        f"AC run hours: AC 1 {v('ac1_runtime_h', '{:.1f}')} h, AC 2 {v('ac2_runtime_h', '{:.1f}')} h",
    ]
    return "\n".join(lines)


def month_bounds(now, previous=True):
    """(start, stop, label) of the previous calendar month (or the current one up to now)."""
    first = now.replace(day=1, hour=0, minute=0, second=0, microsecond=0)
    if not previous:
        return first, now, first.strftime("%B %Y") + " (month to date)"
    start = (first - timedelta(days=1)).replace(day=1)
    return start, first, start.strftime("%B %Y")


def due(now, last_sent, hour=8):
    """True once per day at or after `hour` local time. last_sent is the date already sent (or None)."""
    return now.hour >= hour and last_sent != now.date()


if __name__ == "__main__":                            # preview: python routing.py
    print(compose("ac_failed", "AC 1 failed: not turning while on duty. AC 2 is running.", ("NOC", "HVAC"), "both"))
