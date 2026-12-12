"""Generate local, plain-language advisory drafts from the current modelling context."""

from dataclasses import dataclass
from datetime import datetime

from pravah.mobility.routing import IST, utc_stamp

LANGUAGES = ("en", "mr", "hi")
DIGITS = str.maketrans("0123456789", "०१२३४५६७८९")

COPY = {
    "en": {
        "levels": {"GREEN": "Low modelled flood risk", "YELLOW": "Waterlogging possible",
                   "ORANGE": "Significant flooding possible", "RED": "Severe flooding possible"},
        "pilot": "{place}, {time}. Peak estimated water depth in this pilot is {peak} cm.",
        "streets": "Streets to check: {streets}.",
        "closure": "Verified closure reports: {streets}.",
        "local": "{street}: {depth} cm at this time, up to {peak} cm in the remaining frames.",
        "local_closure": "A verified report marks this spot as closed.",
        "refuge": "Nearby place marked dry in the model: {site}. Confirm access before relying on it.",
        "travel": ["Walking: Stay out of standing or moving floodwater.",
                   "Two-wheelers: Turn back at flooded sections and closures.",
                   "Cars: Avoid flooded roads and follow local diversions."],
        "action": "Check local instructions before you leave. Follow official evacuation directions if issued.",
        "caveat": "Model estimate; it cannot confirm safe passage.",
        "replay": "Archived simulation.",
        "experiment": "What-if simulation.",
        "share_travel": "Avoid floodwater on foot or by vehicle. Obey closures.",
        "cell": "Selected location",
        "unit": "cm",
    },
    "mr": {
        "levels": {"GREEN": "पाणी साचण्याची शक्यता कमी", "YELLOW": "पाणी साचण्याची शक्यता",
                   "ORANGE": "मोठ्या प्रमाणात पाणी साचण्याची शक्यता", "RED": "गंभीर पूरस्थितीची शक्यता"},
        "pilot": "{place}, {time}. या भागात पाण्याची कमाल अंदाजित खोली {peak} सेंमी.",
        "streets": "या रस्त्यांची स्थिती तपासा: {streets}.",
        "closure": "रस्ते बंद असल्याच्या पडताळलेल्या नोंदी: {streets}.",
        "local": "{street} येथे आत्ता {depth} सेंमी; उरलेल्या वेळेत {peak} सेंमीपर्यंत पाणी असण्याचा अंदाज.",
        "local_closure": "या ठिकाणी रस्ता बंद असल्याची नोंद पडताळली आहे.",
        "refuge": "अंदाजानुसार जवळचे कोरडे ठिकाण: {site}. तिथे जाता येते का, हे आधी तपासा.",
        "travel": ["पादचारी: साचलेल्या किंवा वाहत्या पाण्यात उतरू नका.",
                   "दुचाकी: पाणी साचलेला किंवा बंद रस्ता दिसल्यास माघारी फिरा.",
                   "कार: पाण्याखालील रस्ते टाळा आणि स्थानिक वळणमार्ग वापरा."],
        "action": "निघण्यापूर्वी स्थानिक प्रशासनाच्या सूचना तपासा. स्थलांतराचा आदेश दिल्यास त्याचे पालन करा.",
        "caveat": "हा मॉडेलचा अंदाज आहे; मार्ग सुरक्षित असल्याची खात्री नाही.",
        "replay": "जुन्या घटनेचे अनुकरण.",
        "experiment": "काल्पनिक परिस्थितीचे अनुकरण.",
        "share_travel": "पाण्यातून पायी किंवा वाहनाने जाऊ नका. रस्ता बंद असल्यास माघारी फिरा.",
        "cell": "निवडलेले ठिकाण",
        "unit": "सेंमी",
    },
    "hi": {
        "levels": {"GREEN": "जलभराव की संभावना कम", "YELLOW": "जलभराव की संभावना",
                   "ORANGE": "काफी जलभराव की संभावना", "RED": "गंभीर बाढ़ की संभावना"},
        "pilot": "{place}, {time}। इस इलाके में पानी की अधिकतम अनुमानित गहराई {peak} सेमी है।",
        "streets": "इन सड़कों की स्थिति जाँचें: {streets}।",
        "closure": "सड़क बंद होने की सत्यापित सूचनाएँ: {streets}।",
        "local": "{street} पर अभी {depth} सेमी और बाकी समय में {peak} सेमी तक पानी का अनुमान है।",
        "local_closure": "इस जगह सड़क बंद होने की सूचना सत्यापित है।",
        "refuge": "मॉडल के अनुसार पास की सूखी जगह: {site}। जाने से पहले वहाँ पहुँचने की स्थिति जाँचें।",
        "travel": ["पैदल: जमा या बहते पानी में न उतरें।",
                   "दोपहिया: जलभराव या बंद रास्ता दिखने पर वापस लौटें।",
                   "कार: पानी भरी सड़क से बचें और स्थानीय वैकल्पिक रास्ते का पालन करें।"],
        "action": "निकलने से पहले स्थानीय प्रशासन के निर्देश देखें। जगह खाली करने का आदेश मिले तो उसका पालन करें।",
        "caveat": "यह मॉडल का अनुमान है; रास्ता सुरक्षित होने की पुष्टि नहीं है।",
        "replay": "पुरानी घटना का अनुकरण।",
        "experiment": "काल्पनिक स्थिति का अनुकरण।",
        "share_travel": "पानी से पैदल या वाहन से न गुजरें। बंद रास्तों से दूर रहें।",
        "cell": "चुनी हुई जगह",
        "unit": "सेमी",
    },
}
PLACES = {
    "kurla": {"mr": "कुर्ला, मुंबई", "hi": "कुर्ला, मुंबई"},
    "pune": {"mr": "सिंहगड रस्ता, पुणे", "hi": "सिंहगढ़ रोड, पुणे"},
    "pcmc": {"mr": "जुनी सांगवी, पिंपरी-चिंचवड", "hi": "ओल्ड सांगवी, पिंपरी-चिंचवड़"},
}
STREETS = {
    "Nehru Nagar Police Station Marg": "नेहरू नगर पोलीस स्टेशन मार्ग",
    "Bhiva Bapu Magre Marg": "भिवा बापू मगर मार्ग",
    "Mother Dairy Road": "मदर डेअरी रोड",
    "Sinhagad Road": "सिंहगड रोड",
    "Suncity Road": "सनसिटी रोड",
}


def depth_level(depth):
    return "RED" if depth >= 35 else "ORANGE" if depth >= 20 else "YELLOW" if depth >= 10 else "GREEN"


@dataclass(frozen=True)
class AdvisoryContext:
    pilot_id: str
    study_area: str
    time: datetime
    scenario: str
    alert_level: str
    peak_depth_cm: float
    affected_streets: list[str]
    verified_road_closures: list[str]
    selected_cell: dict | None = None
    sim_id: str | None = None
    archived: bool = False
    boundary_forcing: dict | None = None


def _one(context, lang):
    copy = COPY[lang]
    place = PLACES.get(context.pilot_id, {}).get(lang, context.study_area)
    timestamp = context.time.astimezone(IST).strftime("%d/%m/%Y %H:%M IST")
    def local_number(value):
        number = f"{value:.1f}"
        return number.translate(DIGITS) if lang != "en" else number

    def street(value):
        return STREETS.get(value, value) if lang != "en" else value

    if lang != "en":
        timestamp = timestamp.translate(DIGITS)
    affected = [street(name) for name in context.affected_streets if name]
    closed = [street(name) for name in context.verified_road_closures if name]
    label = copy["experiment"] if context.sim_id else copy["replay"] if context.archived else ""
    peak = local_number(context.peak_depth_cm)
    summary = [label, copy["pilot"].format(place=place, time=timestamp, peak=peak)]
    if affected:
        summary.append(copy["streets"].format(streets=", ".join(affected)))
    if closed:
        summary.append(copy["closure"].format(streets=", ".join(closed)))
    cell = context.selected_cell
    if cell:
        summary.append(copy["local"].format(street=street(cell.get("street_name") or copy["cell"]),
                                           depth=local_number(cell["depth_cm"]),
                                           peak=local_number(cell["peak_remaining_depth_cm"])))
        if cell.get("road_blocked"):
            summary.append(copy["local_closure"])
        if cell.get("nearest_dry_refuge"):
            summary.append(copy["refuge"].format(site=cell["nearest_dry_refuge"]))

    locations = closed or ([street(cell["street_name"])] if cell and cell.get("street_name") else affected)
    locations = list(dict.fromkeys(locations))
    strip_names = ", ".join(locations[:2])
    first = " ".join(part for part in (label, f"{place} · {timestamp} · {context.alert_level} · {peak} {copy['unit']}.") if part)
    ending = f"{copy['share_travel']} {copy['caveat']}"
    if not closed and cell and cell.get("road_blocked"):
        ending = f"{copy['local_closure']} {ending}"
    # Keep the location compact while retaining the timestamp and both safety statements.
    if strip_names:
        maximum = max(0, min(100, 419 - len(first) - len(ending) - len(copy["closure" if closed else "streets"]) - 2))
        if len(strip_names) > maximum:
            strip_names = strip_names[:max(0, maximum - 1)].rstrip() + "…"
        first += " " + copy["closure" if closed else "streets"].format(streets=strip_names)
    return {
        "alert_level": context.alert_level, "language": lang, "headline": copy["levels"][context.alert_level],
        "summary": " ".join(part for part in summary if part),
        "travel_guidance": copy["travel"],
        "recommended_action": f"{copy['action']} {copy['caveat']}",
        "share_text": f"{first} {ending}",
    }


def build_advisory(context: AdvisoryContext, lang="en") -> dict:
    if lang not in (*LANGUAGES, "all"):
        raise ValueError("Choose language en, mr, hi or all.")
    meta = {
        "alert_level": context.alert_level, "language": lang, "pilot_id": context.pilot_id,
        "study_area": context.study_area, "valid_time_utc": utc_stamp(context.time),
        "valid_time_ist": context.time.astimezone(IST).strftime("%d %b %Y, %H:%M IST"),
        "scenario": context.scenario, "sim_id": context.sim_id,
        "peak_depth_cm": round(context.peak_depth_cm, 2), "affected_streets": context.affected_streets,
        "verified_road_closures": context.verified_road_closures, "selected_cell": context.selected_cell,
    }
    if context.boundary_forcing:
        meta["boundary_forcing"] = context.boundary_forcing
    if lang == "all":
        return {**meta, "advisories": {code: _one(context, code) for code in LANGUAGES}}
    return {**meta, **_one(context, lang)}


def top_road_names(roads, depths, *, minimum=10, limit=3):
    peaks = {}
    for cell, names in roads.by_cell.items():
        if depths[cell] < minimum:
            continue
        for name in names:
            if not name.startswith("Unnamed "):
                peaks[name] = max(depths[cell], peaks.get(name, 0))
    return sorted(peaks, key=lambda name: (-peaks[name], name))[:limit]


CITY_COPY = {
    "en": {
        "cities": {"mumbai": "Mumbai", "pune": "Pune", "pcmc": "Pimpri-Chinchwad"},
        "labels": {"OPEN": "Below caution threshold", "CAUTION": "Waterlogging caution",
                   "SUBMERGED": "Modelled inundation", "UNAVAILABLE": "Depth unavailable"},
        "city_peak": "City peak forecast depth from this frame: {peak} cm.",
        "local": "{place}: {status}. Area maximum at this time {current} cm, peak {peak} cm.",
        "unavailable": "{place}: terrain depth data are unavailable at this point.",
        "watch": "Watch these road locations: {places}.",
        "call": "Municipal control room {number}. Emergency 112.",
        "guidance": "Model screening limits in cm: walking 10, two-wheeler 15, car 25, emergency vehicle 40.",
    },
    "mr": {
        "cities": {"mumbai": "मुंबई", "pune": "पुणे", "pcmc": "पिंपरी-चिंचवड"},
        "labels": {"OPEN": "सावधगिरीच्या मर्यादेपेक्षा कमी", "CAUTION": "पाणी साचण्याची शक्यता",
                   "SUBMERGED": "पाणी साचण्याचा गंभीर अंदाज", "UNAVAILABLE": "खोलीची माहिती उपलब्ध नाही"},
        "city_peak": "या वेळेपासून शहरात पाण्याची कमाल अंदाजित खोली {peak} सेंमी.",
        "local": "{place}: {status}. आजूबाजूला या वेळी कमाल {current} सेंमी, संपूर्ण कालावधीत कमाल {peak} सेंमी.",
        "unavailable": "{place}: या ठिकाणी पाण्याच्या खोलीचा अंदाज उपलब्ध नाही.",
        "watch": "या ठिकाणांची स्थिती तपासा: {places}.",
        "call": "महापालिका नियंत्रण कक्ष {number}. आपत्कालीन मदत 112.",
        "guidance": "मॉडेलच्या मर्यादा: पायी १०, दुचाकी १५, कार २५, आपत्कालीन वाहन ४० सेंमी.",
    },
    "hi": {
        "cities": {"mumbai": "मुंबई", "pune": "पुणे", "pcmc": "पिंपरी-चिंचवड़"},
        "labels": {"OPEN": "सावधानी की सीमा से कम", "CAUTION": "जलभराव की आशंका",
                   "SUBMERGED": "गंभीर जलभराव का अनुमान", "UNAVAILABLE": "गहराई उपलब्ध नहीं"},
        "city_peak": "इस समय से शहर में पानी की अधिकतम अनुमानित गहराई {peak} सेमी है।",
        "local": "{place}: {status}। आसपास अभी अधिकतम {current} सेमी, पूरी अवधि में अधिकतम {peak} सेमी।",
        "unavailable": "{place}: इस जगह पानी की गहराई का अनुमान उपलब्ध नहीं है।",
        "watch": "इन जगहों की स्थिति जाँचें: {places}।",
        "call": "नगर नियंत्रण कक्ष {number}। आपात सहायता 112।",
        "guidance": "मॉडल की सीमाएँ: पैदल १०, दोपहिया १५, कार २५, आपात वाहन ४० सेमी।",
    },
}
CITY_LOCAL_NAMES = {
    "andheri_subway": ("अंधेरी सबवे · पश्चिमेकडील रस्ता", "अंधेरी सबवे · पश्चिम मार्ग"),
    "milan_subway": ("मिलन सबवे", "मिलन सबवे"), "hindmata": ("हिंदमाता", "हिंदमाता"),
    "dadar_tt": ("दादर टीटी", "दादर टीटी"), "kurla": ("कुर्ला", "कुर्ला"), "sion": ("शीव", "सायन"),
    "baner": ("बाणेर", "बानेर"), "wakad": ("वाकड", "वाकड"), "swargate": ("स्वारगेट", "स्वारगेट"),
    "sinhagad_road": ("सिंहगड रस्ता", "सिंहगढ़ रोड"), "kothrud": ("कोथरूड", "कोथरूड"),
    "sangamwadi": ("संगमवाडी", "संगमवाडी"), "yerwada": ("येरवडा", "यरवदा"), "katraj": ("कात्रज", "कात्रज"),
    "old_sangvi": ("जुनी सांगवी", "ओल्ड सांगवी"), "dapodi": ("दापोडी", "दापोडी"),
    "pimpri": ("पिंपरी", "पिंपरी"), "chinchwad": ("चिंचवड", "चिंचवड़"),
    "kasarwadi": ("कासारवाडी", "कासारवाडी"),
}


def build_city_advisory(summary, time, lang="en", *, locality=None, sim_id=None, archived=False):
    """Use verified contacts and preserve the context of a baseline or what-if run."""
    if lang not in (*LANGUAGES, "all"):
        raise ValueError("Choose language en, mr, hi or all.")
    city = summary["city_id"]
    tier = summary["alert_level"]
    time_ist = time.astimezone(IST)
    contacts = summary["official_helplines"]
    primary = next(item["phone"] for item in contacts if item["kind"] == "municipal_emergency")
    affected = (summary["submerged_chokepoints"] + summary["caution_chokepoints"])[:5]

    def render(language):
        copy, civic = COPY[language], CITY_COPY[language]

        def localized(value):
            return value if language == "en" else value.translate(DIGITS)

        def place(site):
            translations = CITY_LOCAL_NAMES.get(site["id"])
            return translations[("mr", "hi").index(language)] if translations and language != "en" else site["name"]

        backup = next((item["phone"] for item in contacts if item["kind"] == "municipal_emergency_backup"), None)
        suffix = civic["call"].format(number=f"{primary} / {backup}" if backup else primary)
        mode = copy["experiment"] if sim_id else copy["replay"] if archived else ""
        heading = f"{civic['cities'][city]} · {localized(time_ist.strftime('%d/%m/%Y %H:%M IST'))} · {tier}."
        overview = civic["city_peak"].format(peak=localized(f"{summary['peak_remaining_depth_cm']:.1f}"))
        focused = ""
        if locality:
            status = locality["status"]
            if status == "UNAVAILABLE":
                focused = civic["unavailable"].format(place=place(locality))
            else:
                focused = civic["local"].format(
                    place=place(locality), status=civic["labels"][status],
                    current=localized(f"{locality['local_max_depth_cm']:.1f}"),
                    peak=localized(f"{locality['peak_depth_cm']:.1f}"),
                )
        watched = civic["watch"].format(places=", ".join(map(place, affected))) if affected and not locality else ""
        narrative = " ".join(part for part in (mode, overview, focused, watched) if part)
        intro = " ".join(part for part in (mode, heading) if part)
        concise = focused or (civic["watch"].format(places=", ".join(map(place, affected[:2]))) if affected else overview)
        ending = f"{copy['share_travel']} {copy['caveat']} {suffix}"
        limit = max(0, 447 - len(intro) - len(ending))
        if len(concise) > limit:
            concise = concise[:limit - 1].rstrip() + "…" if limit else ""
        return {
            "language": language, "headline": copy["levels"][tier], "summary": narrative,
            "travel_guidance": copy["travel"], "vehicle_clearance_guidance": f"{civic['guidance']} {copy['caveat']}",
            "share_text": " ".join(part for part in (intro, concise, ending) if part),
        }

    site_fields = ("id", "name", "status", "local_max_depth_cm", "peak_depth_cm")
    payload = {
        "city_id": city, "language": lang, "alert_level": tier, "sim_id": sim_id,
        "valid_time_utc": utc_stamp(time), "valid_time_ist": time_ist.strftime("%d %b %Y, %H:%M IST"),
        "peak_remaining_depth_cm": summary["peak_remaining_depth_cm"],
        "locality": {key: locality[key] for key in site_fields} if locality else None,
        "affected_chokepoints": [{key: item[key] for key in site_fields} for item in affected],
        "official_helplines": contacts,
    }
    if summary.get("boundary_forcing"):
        payload["boundary_forcing"] = summary["boundary_forcing"]
    return ({**payload, "advisories": {code: render(code) for code in LANGUAGES}} if lang == "all"
            else {**payload, **render(lang)})
