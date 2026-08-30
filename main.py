import html
import io
import json
import os
import re
import xml.etree.ElementTree as ET
import zipfile
from datetime import datetime, timezone
from typing import Optional

import requests

NHC_CURRENT_STORMS_URL = "https://www.nhc.noaa.gov/CurrentStorms.json"
NHC_ATLANTIC_OUTLOOK_RSS = "https://www.nhc.noaa.gov/gtwo.xml"
NHC_ATLANTIC_OUTLOOK_KMZ = "https://www.nhc.noaa.gov/xgtwo/gtwo_atl.kmz"
NHC_ATLANTIC_OUTLOOK_PAGE = "https://www.nhc.noaa.gov/gtwo.php?basin=atlc"
USER_AGENT = "(hurricane-tracker-bot, contact@example.com)"

ALERT_ENV = os.getenv("ALERT_ENV", "prod").strip().lower()
DISCORD_TEST_WEBHOOK_URL = os.getenv("DISCORD_TEST_WEBHOOK_URL", "").strip()
DISCORD_WEBHOOK_URL = os.getenv("DISCORD_WEBHOOK_URL", "").strip()
FORCE_ALERT_SEND = os.getenv("FORCE_ALERT_SEND", "").strip().lower() in {"1", "true", "yes", "on"}
ALERT_STATE_FILE = "alert_state.json"

INVEST_HIGH_RISK_THRESHOLD = 50

# Longitude values are negative in the Western hemisphere.
LONGITUDE_MEDIUM_BOUNDARY = -55.0
LONGITUDE_HIGH_BOUNDARY = -75.0

CARIBBEAN_BOX = {
    "lat_min": 10.0,
    "lat_max": 28.0,
    "lon_min": -85.0,
    "lon_max": -58.0,
}

CADENCE_HOURS = {
    "low": 12,
    "medium": 6,
    "high": 3,
}

DAILY_SUMMARY_CADENCE_HOURS = 24
DAILY_SUMMARY_STATE_KEY = "__daily_summary__"

TIER_META = {
    "low": {"emoji": "🌀", "label": "LOW", "color": 3447003},
    "medium": {"emoji": "⚠️", "label": "MEDIUM", "color": 15105570},
    "high": {"emoji": "🚨", "label": "HIGH", "color": 15158332},
}


def resolve_webhook_target() -> tuple[str, str]:
    if ALERT_ENV == "test":
        return DISCORD_TEST_WEBHOOK_URL, "DISCORD_TEST_WEBHOOK_URL"
    if ALERT_ENV == "prod":
        return DISCORD_WEBHOOK_URL, "DISCORD_WEBHOOK_URL"
    if ALERT_ENV == "auto":
        if DISCORD_TEST_WEBHOOK_URL:
            return DISCORD_TEST_WEBHOOK_URL, "DISCORD_TEST_WEBHOOK_URL"
        return DISCORD_WEBHOOK_URL, "DISCORD_WEBHOOK_URL"

    print(f"Unknown ALERT_ENV '{ALERT_ENV}', defaulting to prod routing.")
    return DISCORD_WEBHOOK_URL, "DISCORD_WEBHOOK_URL"


def normalize_coordinate(value: object) -> Optional[float]:
    if value is None:
        return None
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


def parse_invest_risk_percent(summary: str) -> Optional[int]:
    percentages = [int(match) for match in re.findall(r"(\d{1,3})\s*percent", summary, flags=re.IGNORECASE)]
    if not percentages:
        return None
    return max(percentages)


def in_caribbean_bahamas_box(lat: float, lon: float) -> bool:
    return (
        CARIBBEAN_BOX["lat_min"] <= lat <= CARIBBEAN_BOX["lat_max"]
        and CARIBBEAN_BOX["lon_min"] <= lon <= CARIBBEAN_BOX["lon_max"]
    )


def tier_from_longitude(lon: float) -> str:
    if lon > LONGITUDE_MEDIUM_BOUNDARY:
        return "low"
    if lon > LONGITUDE_HIGH_BOUNDARY:
        return "medium"
    return "high"


def classify_alert_zone(lat: float, lon: float) -> dict:
    base_tier = tier_from_longitude(lon)
    in_box = in_caribbean_bahamas_box(lat, lon)
    # Outside the Caribbean/Bahamas box, keep urgency conservative.
    tier = base_tier if in_box else "low"
    return {
        "tier": tier,
        "base_tier": base_tier,
        "in_box": in_box,
    }


def load_alert_state() -> dict:
    if not os.path.exists(ALERT_STATE_FILE):
        return {}

    try:
        with open(ALERT_STATE_FILE, "r", encoding="utf-8") as file:
            payload = json.load(file)
            if isinstance(payload, dict):
                return payload
    except (json.JSONDecodeError, OSError):
        pass

    return {}


def save_alert_state(state: dict) -> None:
    with open(ALERT_STATE_FILE, "w", encoding="utf-8") as file:
        json.dump(state, file, indent=2, sort_keys=True)


def parse_iso_utc(timestamp: str) -> Optional[datetime]:
    try:
        parsed = datetime.fromisoformat(timestamp)
    except ValueError:
        return None

    if parsed.tzinfo is None:
        return parsed.replace(tzinfo=timezone.utc)
    return parsed.astimezone(timezone.utc)


def should_send_alert(state: dict, key: str, tier: str, now_utc: datetime) -> tuple[bool, Optional[float]]:
    if FORCE_ALERT_SEND:
        return True, None

    cadence_hours = CADENCE_HOURS[tier]
    previous_ts = ((state.get(key) or {}).get("tiers") or {}).get(tier)
    if not previous_ts:
        return True, None

    previous_dt = parse_iso_utc(previous_ts)
    if previous_dt is None:
        return True, None

    elapsed_hours = (now_utc - previous_dt).total_seconds() / 3600.0
    if elapsed_hours >= cadence_hours:
        return True, None

    return False, cadence_hours - elapsed_hours


def mark_alert_sent(state: dict, key: str, tier: str, now_utc: datetime) -> None:
    record = state.setdefault(key, {"tiers": {}})
    tiers = record.setdefault("tiers", {})
    tiers[tier] = now_utc.isoformat()


def send_discord_message(payload: dict) -> bool:
    webhook_url, webhook_source = resolve_webhook_target()
    if not webhook_url:
        print(
            "Discord webhook not configured for current ALERT_ENV. "
            "Set ALERT_ENV=test with DISCORD_TEST_WEBHOOK_URL, or ALERT_ENV=prod with DISCORD_WEBHOOK_URL."
        )
        return False

    if webhook_source == "DISCORD_TEST_WEBHOOK_URL":
        print("Routing alert to testing Discord webhook.")
    else:
        print("Routing alert to production Discord webhook.")

    response = requests.post(webhook_url, json=payload, timeout=15)
    if response.status_code in {200, 204}:
        return True

    print(f"Discord webhook error: {response.status_code} {response.text[:200]}")
    return False


def is_image_url(url: str) -> bool:
    clean = url.lower().split("?", 1)[0]
    return clean.endswith((".png", ".jpg", ".jpeg", ".gif", ".webp"))


def to_cone_graphics_url(url: str) -> str:
    if not url:
        return url
    if "#contents" in url and "cone" in url:
        return url
    base = url.split("#", 1)[0]
    if "?" in base:
        return f"{base}&cone#contents"
    return f"{base}?cone#contents"


def build_storm_alert_payload(storm: dict, lat: float, lon: float, zone_info: dict) -> dict:
    tier_key = zone_info["tier"]
    tier_meta = TIER_META[tier_key]
    cadence = CADENCE_HOURS[zone_info["tier"]]
    advisory_url = storm.get("advisory_url") or ""
    graphics_url = storm.get("graphics_url") or ""
    cone_graphics_url = to_cone_graphics_url(graphics_url)
    embed = {
        "title": f"{tier_meta['emoji']} [{tier_meta['label']}] Atlantic Storm Alert",
        "description": f"{storm['classification_label']} {storm['name']} ({storm['id']})",
        "color": tier_meta["color"],
        "fields": [
            {"name": "Location", "value": f"{lat:.2f}, {lon:.2f}", "inline": True},
            {"name": "Cadence", "value": f"Every {cadence}h", "inline": True},
            {
                "name": "Zone Status",
                "value": (
                    f"Longitude tier: {zone_info['base_tier']}\\n"
                    f"Caribbean/Bahamas box: {'yes' if zone_info['in_box'] else 'no'}"
                ),
                "inline": False,
            },
        ],
        "timestamp": datetime.now(timezone.utc).isoformat(),
    }

    if advisory_url:
        embed["url"] = advisory_url
        embed["fields"].append({"name": "Public Advisory", "value": advisory_url, "inline": False})

    if cone_graphics_url:
        embed["fields"].append({"name": "NHC Forecast Graphics", "value": cone_graphics_url, "inline": False})
        if is_image_url(graphics_url):
            embed["image"] = {"url": graphics_url}

    return {
        "content": f"{tier_meta['emoji']} Storm watch update for USA/Cuba relevance.",
        "embeds": [embed],
    }


def build_invest_alert_payload(invest: dict, lat: float, lon: float, zone_info: dict, risk_percent: int) -> dict:
    tier_key = zone_info["tier"]
    tier_meta = TIER_META[tier_key]
    cadence = CADENCE_HOURS[zone_info["tier"]]
    outlook_url = invest.get("link") or NHC_ATLANTIC_OUTLOOK_PAGE
    embed = {
        "title": f"{tier_meta['emoji']} [{tier_meta['label']}] Atlantic Invest Alert",
        "description": f"{invest['id']} high-risk invest update",
        "color": tier_meta["color"],
        "fields": [
            {"name": "Risk", "value": f"{risk_percent}%", "inline": True},
            {"name": "Location", "value": f"{lat:.2f}, {lon:.2f}", "inline": True},
            {"name": "Cadence", "value": f"Every {cadence}h", "inline": True},
            {
                "name": "Zone Status",
                "value": (
                    f"Longitude tier: {zone_info['base_tier']}\\n"
                    f"Caribbean/Bahamas box: {'yes' if zone_info['in_box'] else 'no'}"
                ),
                "inline": False,
            },
            {"name": "Atlantic Outlook", "value": outlook_url, "inline": False},
        ],
        "url": outlook_url,
        "timestamp": datetime.now(timezone.utc).isoformat(),
    }

    return {
        "content": f"{tier_meta['emoji']} Invest watch update for USA/Cuba relevance.",
        "embeds": [embed],
    }


def should_send_daily_summary(state: dict, now_utc: datetime) -> bool:
    if FORCE_ALERT_SEND:
        return True

    previous_ts = state.get(DAILY_SUMMARY_STATE_KEY)
    if not previous_ts:
        return True

    previous_dt = parse_iso_utc(previous_ts)
    if previous_dt is None:
        return True

    elapsed_hours = (now_utc - previous_dt).total_seconds() / 3600.0
    return elapsed_hours >= DAILY_SUMMARY_CADENCE_HOURS


def mark_daily_summary_sent(state: dict, now_utc: datetime) -> None:
    state[DAILY_SUMMARY_STATE_KEY] = now_utc.isoformat()


def build_daily_summary_payload(active_storms: list[dict], invests: list[dict], now_utc: Optional[datetime] = None) -> dict:
    if now_utc is None:
        now_utc = datetime.now(timezone.utc)
    now_str = now_utc.strftime("%Y-%m-%d %H:%M UTC")

    if active_storms:
        storm_lines = [f"• {s['classification_label']} {s['name']} ({s['id']})" for s in active_storms]
        description = "**Active Atlantic storms:**\n" + "\n".join(storm_lines)
        content = "🌀 Daily Atlantic weather summary — active storms detected."
    elif invests:
        invest_lines = [
            f"• {inv['id']} — {inv.get('risk_percent') or '?'}% risk" for inv in invests
        ]
        description = "**No active storms.** Atlantic invests being monitored:\n" + "\n".join(invest_lines)
        content = "🌊 Daily Atlantic weather summary — no active storms, invests under watch."
    else:
        description = "No active Atlantic tropical cyclones or high-risk invests at this time."
        content = "✅ Daily Atlantic weather summary — all clear."

    embed = {
        "title": "📋 Daily Atlantic Weather Summary",
        "description": description,
        "color": 3447003,
        "footer": {"text": f"Generated {now_str} · NHC data"},
        "timestamp": now_utc.isoformat(),
    }

    return {"content": content, "embeds": [embed]}


ACTIVE_STORM_CLASSIFICATIONS = {
    "TD": "Tropical Depression",
    "TS": "Tropical Storm",
    "HU": "Hurricane",
    "PTC": "Potential Tropical Cyclone",
    "EX": "Extratropical Cyclone",
    "LO": "Remnant Low",
    "SD": "Subtropical Depression",
    "SS": "Subtropical Storm",
}


def is_supported_active_storm_classification(classification: str) -> bool:
    return str(classification).upper() in ACTIVE_STORM_CLASSIFICATIONS


def classify_storm_label(classification: str) -> str:
    return ACTIVE_STORM_CLASSIFICATIONS.get(str(classification).upper(), str(classification))


def get_active_atlantic_storms() -> list[dict]:
    headers = {"User-Agent": USER_AGENT}
    response = requests.get(NHC_CURRENT_STORMS_URL, headers=headers, timeout=20)
    response.raise_for_status()
    payload = response.json()

    active = payload.get("activeStorms", [])
    atlantic_storms = []

    for storm in active:
        # NHC basin id uses "al" prefix for Atlantic storms (e.g., al052026).
        storm_id = str(storm.get("id", "")).lower()
        if not storm_id.startswith("al"):
            continue

        classification = str(storm.get("classification", "")).upper()
        if not is_supported_active_storm_classification(classification):
            continue

        atlantic_storms.append(
            {
                "id": storm.get("id", ""),
                "name": storm.get("name", "Unnamed"),
                "classification": classification,
                "classification_label": classify_storm_label(classification),
                "lat": storm.get("latitudeNumeric"),
                "lon": storm.get("longitudeNumeric"),
                "intensity": storm.get("intensity"),
                "movement_dir": storm.get("movementDir"),
                "movement_speed": storm.get("movementSpeed"),
                "last_update": storm.get("lastUpdate"),
                "advisory_url": (storm.get("publicAdvisory") or {}).get("url"),
                "graphics_url": (storm.get("forecastGraphics") or {}).get("url"),
            }
        )

    return atlantic_storms


def get_invest_summaries() -> list[dict]:
    response = requests.get(NHC_ATLANTIC_OUTLOOK_RSS, timeout=20)
    response.raise_for_status()
    root = ET.fromstring(response.content)

    invests = []
    for item in root.findall(".//item"):
        title_node = item.find("title")
        description_node = item.find("description")
        link_node = item.find("link")

        title = title_node.text if title_node is not None and title_node.text else ""
        description = description_node.text if description_node is not None and description_node.text else ""
        link = link_node.text if link_node is not None and link_node.text else NHC_ATLANTIC_OUTLOOK_PAGE

        if "Atlantic" not in title and "atlc" not in link:
            continue

        clean_desc = re.sub(r"<.*?>", "", html.unescape(description))
        blocks = re.split(r"(?=\([A-Z]{2}\d{2}\))", clean_desc)

        for block in blocks:
            if "(AL" not in block:
                continue
            invest_match = re.search(r"\((AL\d{2})\)", block)
            invests.append(
                {
                    "id": invest_match.group(1) if invest_match else "Unknown",
                    "summary": " ".join(block.split()),
                    "link": link.strip() or NHC_ATLANTIC_OUTLOOK_PAGE,
                }
            )

    return invests


def get_invest_coordinates() -> dict:
    headers = {"User-Agent": USER_AGENT}
    response = requests.get(NHC_ATLANTIC_OUTLOOK_KMZ, headers=headers, timeout=20)
    response.raise_for_status()

    with zipfile.ZipFile(io.BytesIO(response.content)) as kmz:
        kml_name = next((name for name in kmz.namelist() if name.lower().endswith(".kml")), None)
        if not kml_name:
            return {}
        kml_bytes = kmz.read(kml_name)

    root = ET.fromstring(kml_bytes)
    points = {}

    for placemark in root.findall(".//{*}Placemark"):
        coord_el = placemark.find(".//{*}coordinates")
        if coord_el is None or not coord_el.text:
            continue

        coord_tokens = coord_el.text.strip().split()
        # Keep only point placemarks. Polygons have many coordinate pairs.
        if len(coord_tokens) != 1:
            continue

        parts = coord_tokens[0].split(",")
        if len(parts) < 2:
            continue

        try:
            lon = float(parts[0])
            lat = float(parts[1])
        except ValueError:
            continue

        discussion_text = ""
        for data in placemark.findall(".//{*}Data"):
            if data.attrib.get("name") != "Discussion":
                continue
            value_node = data.find(".//{*}value")
            if value_node is not None and value_node.text:
                discussion_text = value_node.text.strip()
            break

        invest_match = re.search(r"\((AL\d{2})\)", discussion_text)
        if not invest_match:
            continue

        invest_id = invest_match.group(1)
        if invest_id not in points:
            points[invest_id] = {"lat": lat, "lon": lon}

    return points


def build_storm_sentence(storm: dict) -> str:
    parts = [
        f"{storm['classification_label']} {storm['name']} is currently near {storm['lat']}, {storm['lon']}."
    ]

    if storm.get("intensity"):
        parts.append(f"Maximum sustained winds are about {storm['intensity']} kt.")

    movement_dir = storm.get("movement_dir")
    movement_speed = storm.get("movement_speed")
    if movement_dir is not None and movement_speed is not None:
        parts.append(f"It is moving on a heading of {movement_dir}° at around {movement_speed} kt.")

    if storm.get("last_update"):
        parts.append(f"Last NHC update: {storm['last_update']}.")

    return " ".join(parts)


def make_html(active_storms: list[dict], invests: list[dict]) -> str:
    style_block = """
    <style>
      :root {
        --bg: #f5f7fa;
        --panel: #ffffff;
        --ink: #1f2a37;
        --muted: #4b5563;
        --accent: #0f4c81;
        --accent-soft: #d9e8f6;
        --ok: #1f7a4d;
        --warn: #9a6700;
      }
      * { box-sizing: border-box; }
      body {
        margin: 0;
        font-family: "Georgia", "Times New Roman", serif;
        color: var(--ink);
        background: linear-gradient(180deg, #eaf2fb 0%, var(--bg) 55%, #eef3f8 100%);
      }
      main {
        max-width: 980px;
        margin: 0 auto;
        padding: 24px 16px 40px;
      }
      h1 {
        margin: 0 0 8px;
        color: var(--accent);
        font-size: 2rem;
      }
      .subtitle {
        margin: 0 0 20px;
        color: var(--muted);
        line-height: 1.6;
      }
      .updated {
        display: inline-block;
        margin-bottom: 18px;
        padding: 8px 12px;
        border-radius: 999px;
        background: var(--accent-soft);
        color: #103a61;
        font-size: 0.95rem;
      }
      .card {
        background: var(--panel);
        border: 1px solid #d8e0ea;
        border-left: 6px solid var(--accent);
        border-radius: 10px;
        padding: 16px;
        margin-bottom: 14px;
        box-shadow: 0 4px 14px rgba(20, 35, 56, 0.08);
      }
      .card h2 {
        margin: 0 0 8px;
        font-size: 1.25rem;
      }
      .card p {
        margin: 8px 0;
        line-height: 1.6;
      }
      .links a {
        color: var(--accent);
        text-decoration: none;
        margin-right: 12px;
      }
      .links a:hover {
        text-decoration: underline;
      }
      .status-ok {
        color: var(--ok);
        font-weight: 700;
      }
      .status-warn {
        color: var(--warn);
        font-weight: 700;
      }
      @media (max-width: 700px) {
        h1 { font-size: 1.65rem; }
        .card { padding: 14px; }
      }
    </style>
    """

    generated = datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M UTC")

    if active_storms:
        intro = (
            "This page is showing active Atlantic tropical cyclones first "
            "(tropical depressions, tropical storms, and hurricanes)."
        )
    else:
        intro = (
            "There are no active Atlantic tropical depressions, tropical storms, "
            "or hurricanes right now. Below are the current Atlantic invests to watch."
        )

    html_parts = [
        "<html><head><meta charset='UTF-8'><title>Atlantic Hurricane Tracker</title>",
        style_block,
        "</head><body><main>",
        "<h1>Atlantic Tropical Weather Briefing</h1>",
        f"<p class='subtitle'>{intro}</p>",
        f"<div class='updated'>Generated: {generated}</div>",
    ]

    if active_storms:
        html_parts.append("<p class='status-ok'>Active Atlantic storms detected.</p>")
        for storm in active_storms:
            sentence = build_storm_sentence(storm)
            advisory_link = storm.get("advisory_url")
            graphics_link = storm.get("graphics_url")
            html_parts.append("<section class='card'>")
            html_parts.append(f"<h2>{storm['classification_label']} {storm['name']}</h2>")
            html_parts.append(f"<p>{sentence}</p>")
            html_parts.append("<p class='links'>")
            if advisory_link:
                html_parts.append(f"<a href='{advisory_link}' target='_blank'>Public Advisory</a>")
            if graphics_link:
                html_parts.append(f"<a href='{graphics_link}' target='_blank'>Forecast Graphics</a>")
            html_parts.append("</p>")
            html_parts.append("</section>")
    else:
        html_parts.append("<p class='status-warn'>No active Atlantic storms. Monitoring invests.</p>")
        if not invests:
            html_parts.append("<section class='card'><h2>Atlantic Outlook</h2><p>No active invests are listed in the latest NHC Atlantic outlook feed.</p></section>")
        for invest in invests:
            html_parts.append("<section class='card'>")
            html_parts.append(f"<h2>{invest['id']}</h2>")
            html_parts.append(f"<p>{invest['summary']}</p>")
            if invest.get("lat") is not None and invest.get("lon") is not None:
                html_parts.append(
                    f"<p><strong>Estimated center:</strong> {invest['lat']}, {invest['lon']}</p>"
                )
            html_parts.append(
                f"<p class='links'><a href='{invest['link']}' target='_blank'>Read full NHC Atlantic Outlook</a></p>"
            )
            html_parts.append("</section>")

    html_parts.append("</main></body></html>")
    return "".join(html_parts)


def save_dashboard(html_content: str) -> None:
    hist_dir = "hist"
    os.makedirs(hist_dir, exist_ok=True)

    timestamp = datetime.now().strftime("%Y%m%d_%H%M%S")
    if os.path.exists("index.html"):
        os.rename("index.html", os.path.join(hist_dir, f"index_{timestamp}.html"))

    with open("index.html", "w", encoding="utf-8") as f:
        f.write(html_content)

    print(f"Dashboard updated: index.html (previous version archived as index_{timestamp}.html)")


def main() -> None:
    alert_state = load_alert_state()
    now_utc = datetime.now(timezone.utc)

    active_storms = get_active_atlantic_storms()

    if active_storms:
        for storm in active_storms:
            lat = normalize_coordinate(storm.get("lat"))
            lon = normalize_coordinate(storm.get("lon"))
            if lat is None or lon is None:
                print(f"Skipping alert for {storm.get('id', 'unknown')}: missing coordinates.")
                continue

            zone_info = classify_alert_zone(lat, lon)
            alert_key = f"storm:{storm.get('id') or storm.get('name', 'unknown')}"
            should_send, remaining_hours = should_send_alert(alert_state, alert_key, zone_info["tier"], now_utc)
            if not should_send:
                print(
                    f"Skipping {alert_key} ({zone_info['tier']}) alert; next send in about {remaining_hours:.2f}h."
                )
                continue

            payload = build_storm_alert_payload(storm, lat, lon, zone_info)
            if send_discord_message(payload):
                mark_alert_sent(alert_state, alert_key, zone_info["tier"], now_utc)
                print(f"Sent Discord alert for {alert_key} ({zone_info['tier']}).")

        if should_send_daily_summary(alert_state, now_utc):
            payload = build_daily_summary_payload(active_storms=active_storms, invests=[], now_utc=now_utc)
            if send_discord_message(payload):
                mark_daily_summary_sent(alert_state, now_utc)
                print("Sent daily summary (active storms).")

        save_alert_state(alert_state)
        html_content = make_html(active_storms=active_storms, invests=[])
        save_dashboard(html_content)
        print(f"Active Atlantic storms found: {len(active_storms)}")
        return

    invests = get_invest_summaries()
    invest_points = get_invest_coordinates()

    for invest in invests:
        point = invest_points.get(invest["id"], {})
        invest["lat"] = point.get("lat")
        invest["lon"] = point.get("lon")
        invest["risk_percent"] = parse_invest_risk_percent(invest.get("summary", ""))

    for invest in invests:
        risk_percent = invest.get("risk_percent")
        if risk_percent is None or risk_percent < INVEST_HIGH_RISK_THRESHOLD:
            continue

        lat = normalize_coordinate(invest.get("lat"))
        lon = normalize_coordinate(invest.get("lon"))
        if lat is None or lon is None:
            print(f"Skipping alert for {invest.get('id', 'unknown')}: high risk but no coordinates.")
            continue

        zone_info = classify_alert_zone(lat, lon)
        alert_key = f"invest:{invest.get('id', 'unknown')}"
        should_send, remaining_hours = should_send_alert(alert_state, alert_key, zone_info["tier"], now_utc)
        if not should_send:
            print(
                f"Skipping {alert_key} ({zone_info['tier']}) alert; next send in about {remaining_hours:.2f}h."
            )
            continue

        payload = build_invest_alert_payload(invest, lat, lon, zone_info, risk_percent)
        if send_discord_message(payload):
            mark_alert_sent(alert_state, alert_key, zone_info["tier"], now_utc)
            print(f"Sent Discord alert for {alert_key} ({zone_info['tier']}).")

    if should_send_daily_summary(alert_state, now_utc):
        payload = build_daily_summary_payload(active_storms=[], invests=invests, now_utc=now_utc)
        if send_discord_message(payload):
            mark_daily_summary_sent(alert_state, now_utc)
            print("Sent daily summary (no active storms).")

    save_alert_state(alert_state)

    html_content = make_html(active_storms=[], invests=invests)
    save_dashboard(html_content)
    print(f"No active Atlantic storms. Invests listed: {len(invests)}")


if __name__ == "__main__":
    main()
