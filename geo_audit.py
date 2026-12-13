#!/usr/bin/env python3
"""
GEO Site Auditor - proof of concept
===================================
Checks how easy it is for AI assistants (ChatGPT, Claude, Gemini, Perplexity,
Google AI Overviews, Copilot) to find, read and recommend a small business
website, then explains what to fix in plain language.

This version checks the WEBSITE only. It does not yet ask AI assistants what
they say about the business (that's the visibility checker, geo_visibility.py).

Setup:
    pip install requests beautifulsoup4

Usage:
    python geo_audit.py https://your-business.com
    python geo_audit.py your-business.com --max-pages 8 --html report.html --json report.json

How it works (and how to test it):
    crawl(url, max_pages, session) -> SiteSnapshot   does all the network I/O
    run_checks(snapshot)           -> [Check]         pure: one function per check (see CHECKS)
    score(checks)                  -> int | None      pure
    audit(url, session=None, now=None)                 crawl + checks + score; raises AuditError
                                                       only for unusable input (a bad URL)
Tests pass a fake session object with a .get() method, so everything runs offline.

Notes:
    - Text heuristics (addresses, hours, prices, services, reviews, FAQ) understand English and Hebrew.
    - AI crawler names change over time; review SEARCH_CRAWLERS / TRAINING_CRAWLERS / SIMULATED_CRAWLERS.
    - The "crawler view" visits the homepage again with a user agent that names this tool AND the
      crawler it simulates. It never pretends to be the real crawler and never solves bot checks.
"""

from __future__ import annotations

import argparse
import datetime as dt
import gzip
import html
import json
import re
import sys
import textwrap
import time
from collections import Counter
from dataclasses import dataclass, field, replace
from typing import Callable, Iterable
from urllib.parse import quote, unquote, urldefrag, urljoin, urlsplit, urlunsplit

import requests
from bs4 import BeautifulSoup, NavigableString, Tag
from bs4.dammit import UnicodeDammit
from requests.structures import CaseInsensitiveDict

import geo_fixes as F

TOOL_NAME = "GEO-Audit-POC/0.1"
USER_AGENT = f"Mozilla/5.0 (compatible; {TOOL_NAME})"
ACCEPT_LANGUAGE = "he,en;q=0.8"
TIMEOUT = 15
MAX_BYTES = 3_000_000          # stop reading a response after ~3 MB
DEFAULT_MAX_PAGES = 6

# Crawlers that decide whether AI tools can read and cite the site right now.
SEARCH_CRAWLERS = {
    "Googlebot": "Google Search and AI Overviews",
    "Bingbot": "Bing and Microsoft Copilot",
    "OAI-SearchBot": "ChatGPT search",
    "ChatGPT-User": "ChatGPT opening a link for a user",
    "Claude-SearchBot": "Claude search",
    "Claude-User": "Claude opening a link for a user",
    "PerplexityBot": "Perplexity",
}
# Crawlers that collect AI training data. Blocking them is a business choice,
# so they're reported but not scored.
TRAINING_CRAWLERS = {
    "GPTBot": "OpenAI model training",
    "ClaudeBot": "Anthropic model training",
    "Google-Extended": "Google Gemini (training)",
    "Applebot-Extended": "Apple Intelligence (training)",
    "CCBot": "Common Crawl, used by many AI models",
}
# Crawlers whose view of the homepage we simulate (honestly: the UA names this tool too).
SIMULATED_CRAWLERS = {
    "OAI-SearchBot": "ChatGPT search",
    "ClaudeBot": "Anthropic's crawler for Claude",
    "PerplexityBot": "Perplexity",
}


def crawler_ua(bot: str) -> str:
    """An honest user agent: it names this tool and the crawler it is simulating."""
    return f"Mozilla/5.0 (compatible; {TOOL_NAME}; simulating {bot})"


# schema.org types that mean "a business with a place customers can find". Explicit on purpose:
# Service, TaxiService, FoodService, OnlineBusiness and OnlineStore are NOT local businesses.
LOCAL_BUSINESS_TYPES = {
    "LocalBusiness", "ProfessionalService", "HomeAndConstructionBusiness",
    "AnimalShelter", "ArchiveOrganization", "ChildCare", "DryCleaningOrLaundry", "EmploymentAgency",
    "InternetCafe", "Library", "RadioStation", "RealEstateAgent", "RecyclingCenter", "SelfStorage",
    "ShoppingCenter", "TelevisionStation", "TouristInformationCenter", "TravelAgency",
    # automotive
    "AutomotiveBusiness", "AutoBodyShop", "AutoDealer", "AutoPartsStore", "AutoRental", "AutoRepair",
    "AutoWash", "GasStation", "MotorcycleDealer", "MotorcycleRepair",
    # emergency / government
    "EmergencyService", "FireStation", "Hospital", "PoliceStation", "GovernmentOffice", "PostOffice",
    # entertainment
    "EntertainmentBusiness", "AdultEntertainment", "AmusementPark", "ArtGallery", "Casino",
    "ComedyClub", "MovieTheater", "NightClub",
    # finance / legal
    "FinancialService", "AccountingService", "AutomatedTeller", "BankOrCreditUnion", "InsuranceAgency",
    "LegalService", "Attorney", "Notary",
    # food and drink
    "FoodEstablishment", "Bakery", "BarOrPub", "Brewery", "CafeOrCoffeeShop", "Distillery",
    "FastFoodRestaurant", "IceCreamShop", "Restaurant", "Winery",
    # health and beauty
    "HealthAndBeautyBusiness", "BeautySalon", "DaySpa", "HairSalon", "HealthClub", "NailSalon",
    "TattooParlor",
    # home services
    "Electrician", "GeneralContractor", "HVACBusiness", "HousePainter", "Locksmith", "MovingCompany",
    "Plumber", "RoofingContractor",
    # lodging
    "LodgingBusiness", "BedAndBreakfast", "Campground", "Hostel", "Hotel", "Motel", "Resort",
    "VacationRental",
    # medical
    "MedicalBusiness", "MedicalClinic", "Physician", "Dentist", "Optician", "Pharmacy",
    "CommunityHealth", "Dermatology", "DietNutrition", "Geriatric", "Gynecologic", "Midwifery",
    "Nursing", "Obstetric", "Oncologic", "Optometric", "Otolaryngologic", "Pediatric",
    "Physiotherapy", "PlasticSurgery", "Podiatric", "PrimaryCare", "Psychiatric", "PublicHealth",
    "VeterinaryCare", "DiagnosticLab",
    # sports
    "SportsActivityLocation", "BowlingAlley", "ExerciseGym", "GolfCourse", "PublicSwimmingPool",
    "SkiResort", "SportsClub", "StadiumOrArena", "TennisComplex",
    # stores
    "Store", "BikeStore", "BookStore", "ClothingStore", "ComputerStore", "ConvenienceStore",
    "DepartmentStore", "ElectronicsStore", "Florist", "FurnitureStore", "GardenStore", "GroceryStore",
    "HardwareStore", "HobbyShop", "HomeGoodsStore", "JewelryStore", "LiquorStore", "MensClothingStore",
    "MobilePhoneStore", "MovieRentalStore", "MusicStore", "OfficeEquipmentStore", "OutletStore",
    "PawnShop", "PetStore", "ShoeStore", "SportingGoodsStore", "TireShop", "ToyStore", "WholesaleStore",
}

# ----------------------------------------------------------------- key-page selection

# Link text / URL words that point to the pages AI assistants find most useful, by page type.
# The order of this dict is the order we fill the page budget in.
KEY_PAGE_TYPES = {
    "contact": ["contact", "צור קשר", "צרו קשר", "יצירת קשר", "קשר"],
    "about": ["about", "who we are", "our story", "אודות", "אודותינו", "מי אנחנו", "הסיפור שלנו"],
    "services": ["service", "what we do", "practice", "treatment", "שירות", "שרות", "תחומי עיסוק",
                 "תחומי התמחות", "התמחות", "טיפולים"],
    "faq": ["faq", "question", "שאלות", "ש\"ת", "ש״ת"],
    "prices": ["pricing", "price", "מחיר", "מחירון"],
    "location": ["hours", "location", "visit", "branch", "find us", "directions",
                 "שעות", "מיקום", "הגעה", "סניפים", "סניף"],
    "reviews": ["review", "testimonial", "המלצות", "ביקורות", "ממליצים"],
    "products": ["product", "catalog", "shop", "store", "order", "menu", "מוצרים", "המוצרים", "מוצרינו",
                 "קטלוג", "תפריט", "חנות", "הזמנ"],
}
EXCLUDE_PAGE_RE = re.compile(
    r"terms|privacy|policy|accessibility|cookie[-_ ]?(?:settings|notice)|disclaimer|sitemap|/feed|/tag/|/author/"
    r"|\bcart\b|checkout|\bbasket\b|log-?in|sign-?in|\bregister\b|my-?account|wp-admin|wp-login"
    r"|תקנון|מדיניות|פרטיות|נגישות|תנאי שימוש|תנאי-שימוש|עגלה|קופה|התחברות|הרשמה", re.I)
FILE_EXT_RE = re.compile(r"\.(pdf|jpe?g|png|gif|webp|svg|zip|rar|docx?|xlsx?|pptx?|mp[34]|mov|avi|xml|txt)$", re.I)

# ------------------------------------------------------------------- text patterns

HEB = "\u05d0-\u05ea"                       # Hebrew letters
NOT_HEB_BEFORE = f"(?<![{HEB}])"
NOT_HEB_AFTER = f"(?![{HEB}])"

# --- hours: a time range or a clock time, paired with a day word / day range or an "hours" label.
_T = r"(?:[01]?\d|2[0-4])(?:[:.][0-5]\d)?(?:\s?(?:am|pm|a\.m\.|p\.m\.)(?![a-z]))?"      # 9, 9:00, 8.30, 9am
_T_STRONG = r"(?:(?:[01]?\d|2[0-4])[:.][0-5]\d|(?:[01]?\d)\s?(?:am|pm|a\.m\.|p\.m\.)(?![a-z]))"
_SEP = r"\s*(?:-|–|—|to|until|till|עד)\s*"
_RANGE = rf"(?<![\d:.,]){_T}{_SEP}{_T}(?!\d)"                                           # 9-17, 8.30 – 18.30
_STRONG_RANGE = rf"(?<![\d:.,])(?:{_T_STRONG}{_SEP}{_T}|{_T}{_SEP}{_T_STRONG})(?!\d)"
_TIME = r"(?<![\d:.,])(?:[01]?\d|2[0-4])[:.][0-5]\d(?!\d)"                              # 9:00, 8.30
_AMPM = r"(?<![\d:.,])(?:[01]?\d)\s?(?:am|pm|a\.m\.|p\.m\.)(?![a-z])"
_ANY_TIME = rf"(?:{_RANGE}|{_TIME}|{_AMPM})"
_EN_DAY = (r"\b(?:mon(?:day)?|tue(?:s|sday)?|wed(?:nesday)?|thu(?:r|rs|rsday)?|fri(?:day)?|sat(?:urday)?"
           r"|sun(?:day)?|weekdays|weekends|daily|every day)\b\.?")
_HE_DAY_NAME = r"(?:ראשון|שני|שלישי|רביעי|חמישי|שישי|שבת|מוצ[\"״']ש|מוצאי שבת)"
_HE_DAY_LETTER = rf"(?:[א-ו]|ש(?=['׳]))(?:['׳]{NOT_HEB_AFTER}|(?![{HEB}'׳]))"           # א', ה׳, ו, ש'
_HE_DAY_RANGE = (rf"{NOT_HEB_BEFORE}(?:ימים\s+)?{_HE_DAY_LETTER}\s?[-–]\s?{_HE_DAY_LETTER}"
                 rf"|{NOT_HEB_BEFORE}[ובל]?{_HE_DAY_NAME}\s?(?:[-–]|עד)\s?{_HE_DAY_NAME}{NOT_HEB_AFTER}")
_HE_EXPLICIT_DAY = rf"{NOT_HEB_BEFORE}[ובל]?(?:יום|ימי)\s+(?:{_HE_DAY_NAME}{NOT_HEB_AFTER}|{_HE_DAY_LETTER})"
_EN_LABEL = r"\b(?:opening hours|business hours|office hours|hours of operation|open hours|hours|open)\b\s*:?"
_HE_LABEL = r"שעות\s+(?:ה)?(?:פעילות|פתיחה|קבלת\s+קהל|עבודה|פעילות\s+המשרד)\s*:?"

HOURS_PATTERNS = [
    re.compile(rf"(?:{_HE_DAY_RANGE}|{_HE_EXPLICIT_DAY}|{_EN_DAY}(?:\s?[-–]\s?{_EN_DAY})?)[^\n]{{0,25}}?{_ANY_TIME}", re.I),
    re.compile(rf"{NOT_HEB_BEFORE}[ובל]?{_HE_DAY_NAME}{NOT_HEB_AFTER}\s*:?\s*{_RANGE}", re.I),
    # time first, then the day (table cells often come out in this order): "9:00-17:00 Mon-Fri"
    re.compile(rf"{_RANGE}\s*[:,|]?\s*(?:{_HE_DAY_RANGE}|{_HE_EXPLICIT_DAY}|{_EN_DAY})", re.I),
    re.compile(rf"{_HE_LABEL}[^\n]{{0,40}}?(?:{_RANGE}|{_TIME})", re.I),
    re.compile(rf"{_EN_LABEL}[^\n]{{0,30}}?{_STRONG_RANGE}", re.I),
    re.compile(r"\bopen 24 hours\b|פתוח(?:ים)? 24 שעות", re.I),
]


def find_hours(text: str) -> str | None:
    """Visible opening hours, e.g. 'Mon-Fri 9:00-18:00' or "א'-ה' 8-17". Returns the match or None."""
    for rx in HOURS_PATTERNS:
        m = rx.search(text)
        if m:
            return m.group().strip()
    return None


# --- prices
_NUM = r"\d[\d,]*(?:\.\d{1,2})?"
PRICE_RE = re.compile(
    rf"[$€£₪]\s?{_NUM}"
    rf"|{_NUM}\s?(?:[$€£₪]|(?:USD|EUR|GBP|ILS)\b|(?i:nis)\b|ש['\"״׳]{{0,2}}ח{NOT_HEB_AFTER}|שקלים{NOT_HEB_AFTER}|שקל{NOT_HEB_AFTER})")
COUPON_RE = re.compile(r"\boff\b|%|הנחה|קופון|coupon|discount|save\b|חסכו|חיסכון", re.I)
PRICE_RANGE_RE = re.compile(
    rf"(?:{PRICE_RE.pattern})\s*(?:-|–|—|to|עד|ועד)\s*(?:ל-?)?(?:{PRICE_RE.pattern}|{_NUM})"
    rf"|(?:{_NUM})\s*(?:-|–|—)\s*(?:{PRICE_RE.pattern})"
    rf"|(?:from|מ-?|החל מ-?)\s*(?:{PRICE_RE.pattern})\s*(?:to|ועד|עד)\s*(?:ל-?)?(?:{PRICE_RE.pattern})", re.I)


def _price_key(s: str) -> str:
    digits = re.sub(r"[^\d.]", "", s.replace(",", ""))
    digits = digits.rstrip("0").rstrip(".") if "." in digits else digits
    cur = "$" if "$" in s or "USD" in s else "€" if ("€" in s or "EUR" in s) else "£" if ("£" in s or "GBP" in s) else "₪"
    return cur + digits


def find_prices(text: str) -> list[str]:
    """Distinct prices in the text (coupon amounts like '$25 OFF' or '50 ₪ הנחה' are skipped)."""
    seen: dict[str, str] = {}
    for m in PRICE_RE.finditer(text):
        around = text[max(0, m.start() - 20): m.end() + 15]
        if COUPON_RE.search(around) or not re.search(r"[1-9]", m.group()):
            continue
        seen.setdefault(_price_key(m.group()), m.group().strip())
    return list(seen.values())


def has_price_range(text: str) -> bool:
    return any(not COUPON_RE.search(text[max(0, m.start() - 20): m.end() + 15])
               for m in PRICE_RANGE_RE.finditer(text))


# --- phone numbers
_PS = r"[\s.\-]?"            # optional separator
IL_PHONE_RE = re.compile(
    r"(?<![\d+*])(?:"
    rf"(?:\+|00)\s?972{_PS}(?:\(0\)\s?)?\d{{1,2}}{_PS}\d{{3}}{_PS}\d{{3,4}}"
    rf"|\(?0\d{{1,2}}\)?{_PS}\d{{3}}{_PS}\d{{4}}"
    rf"|\(?0\d{{1,2}}\)?{_PS}\d{{7}}"
    r"|0\d{2}[\s.\-]\d{3}[\s.\-]\d{2}[\s.\-]\d{2}"
    rf"|1{_PS}[5-9]\d\d{_PS}\d{{2,3}}{_PS}\d{{2,3}}{_PS}\d{{0,3}}"
    r")(?!\d)")
NANP_PHONE_RE = re.compile(r"(?<![\d+])(?:\+?1[\s.\-]?)?(?:\([2-9]\d{2}\)\s?|[2-9]\d{2}[\s.\-])[2-9]\d{2}[\s.\-]\d{4}(?!\d)")
INTL_PHONE_RE = re.compile(r"(?<![\d+])\+(?!972)\d{1,3}(?:[\s.\-]?\(?\d{1,4}\)?){2,5}(?!\d)")
STAR_PHONE_RE = re.compile(r"(?<![\w*])\*\d{4}(?![\d*])|(?<![\d*])\d{4}\*(?![\w*])")
IL_DIGITS_RE = re.compile(r"0(?:[23489]\d{7}|[57]\d{8})|1(?:599|700|800)\d{6}")


def _valid_il(raw: str) -> bool:
    digits = re.sub(r"\D", "", raw.replace("(0)", ""))
    if digits.startswith("00972"):
        digits = digits[2:]
    if digits.startswith("972"):
        digits = "0" + digits[3:].lstrip("0")
    return bool(IL_DIGITS_RE.fullmatch(digits))


def find_phone_spans(text: str) -> list[tuple[str, int]]:
    """(number as written, start offset) for every phone number in the text, in text order."""
    spans = [(m.group().strip(), m.start()) for m in IL_PHONE_RE.finditer(text) if _valid_il(m.group())]
    spans += [(m.group().strip(), m.start()) for m in STAR_PHONE_RE.finditer(text)]
    # North American numbers need a '(', '-' or '.': "100 200 500 1000 pieces" is a list of sizes
    spans += [(m.group().strip(), m.start()) for m in NANP_PHONE_RE.finditer(text) if re.search(r"[(\-.]", m.group())]
    for m in INTL_PHONE_RE.finditer(text):
        if 8 <= len(re.sub(r"\D", "", m.group())) <= 15:
            spans.append((m.group().strip(), m.start()))
    return sorted(spans, key=lambda s: s[1])


def find_phones(text: str) -> list[str]:
    """Phone numbers in visible text: Israeli (local, +972, *1234 and 1-700/1-800), North American,
    and other '+country' numbers. Year runs ('2019 2020 2021') and number tables don't count."""
    return list(dict.fromkeys(s for s, _ in find_phone_spans(text)))


FAX_BEFORE_RE = re.compile(r"(?:fax|פקס|פקסימיליה)\W{0,12}$", re.I)


def format_il(local: str) -> str:
    """'0524346148' -> '052-434-6148', '097440724' -> '09-744-0724'."""
    if re.fullmatch(r"0[57]\d{8}", local):
        return f"{local[:3]}-{local[3:6]}-{local[6:]}"
    if re.fullmatch(r"0\d{8}", local):
        return f"{local[:2]}-{local[2:5]}-{local[5:]}"
    if re.fullmatch(r"1(?:599|700|800)\d{6}", local):
        return f"{local[0]}-{local[1:4]}-{local[4:7]}-{local[7:]}"
    return local


def normalize_phone(raw: str, whatsapp: bool = False) -> tuple[str, str, str]:
    """(key, display, problem) for a phone number from a link, text, meta tag or schema.
    Israeli numbers become their local form ('+972-52-434-6148', '972524346148' and '052 434 6148'
    all give key '0524346148'). `problem` explains a malformed number in plain language, e.g. a
    WhatsApp link with 972 followed by a leading 0. key is '' when there are no digits at all."""
    s = unquote(raw or "").strip()
    s = re.sub(r"^(?:tel|callto|sms):", "", s, flags=re.I).strip()
    star = re.fullmatch(r"\*(\d{4})|(\d{4})\*", s.replace(" ", ""))
    if star:
        n = "*" + (star.group(1) or star.group(2))
        return n, n, ""
    plus = s.startswith("+")
    digits = re.sub(r"\D", "", s.replace("(0)", ""))
    if not digits:
        return "", "", ""
    if digits.startswith("00"):
        digits, plus = digits[2:], True
    if digits.startswith("972") and (plus or whatsapp or len(digits) >= 11):
        rest = digits[3:]
        problem = ""
        if rest.startswith("0"):
            problem = (f"has an extra 0 after the country code ({digits}). After 972 the leading 0 is "
                       f"dropped: it should be 972{rest.lstrip('0')}")
            rest = rest.lstrip("0")
        local = "0" + rest
        if not problem and not IL_DIGITS_RE.fullmatch(local):
            problem = f"isn't a valid Israeli number ({digits} has the wrong number of digits)"
        return local, format_il(local), problem
    if digits.startswith("0") and not plus:
        problem = ""
        if not IL_DIGITS_RE.fullmatch(digits):
            problem = f"doesn't look like a valid phone number ({digits})"
        elif whatsapp:
            problem = (f"is missing the country code ({digits}). WhatsApp links need the international "
                       f"form: 972{digits[1:]}")
        return digits, format_il(digits), problem
    if re.fullmatch(r"1(?:599|700|800)\d{6}", digits) and not plus:
        return digits, format_il(digits), ""
    if (len(digits) == 10 and not plus) or (len(digits) == 11 and digits.startswith("1")):
        d = digits[-10:]
        return "+1" + d, f"({d[:3]}) {d[3:6]}-{d[6:]}", ""
    problem = "" if 8 <= len(digits) <= 15 else f"doesn't look like a valid phone number ({digits})"
    return "+" + digits, "+" + digits, problem


def intl_phone(key: str) -> str:
    """'0524346148' -> '+972-52-434-6148' (schema.org and wa.me want the international form)."""
    if re.fullmatch(r"0\d{8,9}", key):
        local = format_il(key)
        return "+972-" + local[1:]
    if key.startswith("+1") and len(key) == 12:
        return f"+1-{key[2:5]}-{key[5:8]}-{key[8:]}"
    return key


WHATSAPP_RE = re.compile(r"(?:^|//)(?:wa\.me/|api\.whatsapp\.com/send|web\.whatsapp\.com/send|chat\.whatsapp\.com/)"
                         r"|^whatsapp://send", re.I)


def whatsapp_number(href: str) -> str:
    """The phone number in a WhatsApp link ('' for group invites or links without one)."""
    h = unquote(str(href or "")).strip()
    m = re.search(r"wa\.me/\+?([\d\s\-]{6,})", h, re.I) or re.search(r"[?&]phone=\+?([\d\s\-]{6,})", h, re.I)
    return re.sub(r"\D", "", m.group(1)) if m else ""

# --- addresses
IL_CITIES = [
    "תל אביב", "תל-אביב", "ת\"א", "ת״א", "ירושלים", "חיפה", "עכו", "רעננה", "כפר סבא", "הרצליה", "נתניה",
    "ראשון לציון", "פתח תקווה", "פתח תקוה", "אשדוד", "באר שבע", "חולון", "בת ים", "רמת גן", "בני ברק",
    "רחובות", "אשקלון", "הוד השרון", "רמת השרון", "גבעתיים", "קריית אונו", "קרית אונו", "מודיעין",
    "בית שמש", "נהריה", "טבריה", "צפת", "עפולה", "כרמיאל", "אילת", "קריית שמונה", "קרית שמונה",
    "קריית גת", "קרית גת", "קריית ביאליק", "קרית ביאליק", "קריית מוצקין", "קרית מוצקין", "קריית ים",
    "קרית ים", "קריית אתא", "קרית אתא", "נצרת", "יקנעם", "יוקנעם", "חדרה", "זכרון יעקב", "קיסריה",
    "אור יהודה", "יהוד", "לוד", "רמלה", "נס ציונה", "יבנה", "גדרה", "קריית מלאכי", "שדרות", "נתיבות",
    "אופקים", "דימונה", "ערד", "מעלה אדומים", "אריאל", "ראש העין", "כפר יונה", "אבן יהודה",
    "טירת כרמל", "נשר", "אור עקיבא", "פרדס חנה", "כרכור", "מבשרת ציון", "גבעת שמואל", "קדימה",
    "שוהם", "אלעד", "ביתר עילית", "מודיעין עילית", "סח'נין", "אום אל-פחם", "רהט", "טייבה",
    "מגדל העמק", "בית שאן", "קצרין", "מעלות", "שלומי", "עתלית", "בנימינה", "גן יבנה", "באר יעקב",
    "קריית עקרון", "מזכרת בתיה", "תל מונד", "כפר קאסם", "קריית טבעון", "קרית טבעון", "גבעת זאב",
    "אפרת", "קרני שומרון", "כפר ורדים", "ראש פינה", "זכרון", "חריש", "יפו",
]
_CITY_ALT = "|".join(re.escape(c) for c in sorted(IL_CITIES, key=len, reverse=True))
# English names of Israeli cities and towns, for English texts (keys as IL_CITIES and sites write them).
CITY_EN = {
    "תל אביב": "Tel Aviv", "תל-אביב": "Tel Aviv", "ת\"א": "Tel Aviv", "ת״א": "Tel Aviv", "תל אביב-יפו": "Tel Aviv-Yafo",
    "תל אביב יפו": "Tel Aviv-Yafo", "יפו": "Jaffa", "ירושלים": "Jerusalem", "חיפה": "Haifa", "עכו": "Acre",
    "רעננה": "Ra'anana", "כפר סבא": "Kfar Saba", "הרצליה": "Herzliya", "נתניה": "Netanya",
    "ראשון לציון": "Rishon LeZion", "פתח תקווה": "Petah Tikva", "פתח תקוה": "Petah Tikva", "אשדוד": "Ashdod",
    "באר שבע": "Beersheba", "חולון": "Holon", "בת ים": "Bat Yam", "רמת גן": "Ramat Gan", "בני ברק": "Bnei Brak",
    "רחובות": "Rehovot", "אשקלון": "Ashkelon", "הוד השרון": "Hod HaSharon", "רמת השרון": "Ramat HaSharon",
    "גבעתיים": "Givatayim", "קריית אונו": "Kiryat Ono", "קרית אונו": "Kiryat Ono", "מודיעין": "Modi'in",
    "בית שמש": "Beit Shemesh", "נהריה": "Nahariya", "טבריה": "Tiberias", "צפת": "Safed", "עפולה": "Afula",
    "כרמיאל": "Karmiel", "אילת": "Eilat", "קריית שמונה": "Kiryat Shmona", "קרית שמונה": "Kiryat Shmona",
    "קריית גת": "Kiryat Gat", "קרית גת": "Kiryat Gat", "קריית ביאליק": "Kiryat Bialik", "קרית ביאליק": "Kiryat Bialik",
    "קריית מוצקין": "Kiryat Motzkin", "קרית מוצקין": "Kiryat Motzkin", "קריית ים": "Kiryat Yam", "קרית ים": "Kiryat Yam",
    "קריית אתא": "Kiryat Ata", "קרית אתא": "Kiryat Ata", "נצרת": "Nazareth", "יקנעם": "Yokneam", "יוקנעם": "Yokneam",
    "חדרה": "Hadera", "זכרון יעקב": "Zikhron Ya'akov", "קיסריה": "Caesarea", "אור יהודה": "Or Yehuda",
    "יהוד": "Yehud", "לוד": "Lod", "רמלה": "Ramla", "נס ציונה": "Ness Ziona", "יבנה": "Yavne", "גדרה": "Gedera",
    "קריית מלאכי": "Kiryat Malakhi", "שדרות": "Sderot", "נתיבות": "Netivot", "אופקים": "Ofakim", "דימונה": "Dimona",
    "ערד": "Arad", "מעלה אדומים": "Ma'ale Adumim", "אריאל": "Ariel", "ראש העין": "Rosh HaAyin", "כפר יונה": "Kfar Yona",
    "אבן יהודה": "Even Yehuda", "טירת כרמל": "Tirat Carmel", "נשר": "Nesher", "אור עקיבא": "Or Akiva",
    "פרדס חנה": "Pardes Hanna", "כרכור": "Karkur", "מבשרת ציון": "Mevaseret Zion", "גבעת שמואל": "Givat Shmuel",
    "קדימה": "Kadima", "שוהם": "Shoham", "אלעד": "Elad", "בית שאן": "Beit She'an", "קצרין": "Katzrin",
    "מגדל העמק": "Migdal HaEmek", "מעלות": "Ma'alot", "שלומי": "Shlomi", "עתלית": "Atlit", "בנימינה": "Binyamina",
    "גן יבנה": "Gan Yavne", "באר יעקב": "Be'er Ya'akov", "מזכרת בתיה": "Mazkeret Batya", "תל מונד": "Tel Mond",
    "קריית טבעון": "Kiryat Tivon", "קרית טבעון": "Kiryat Tivon", "אפרת": "Efrat", "כפר ורדים": "Kfar Vradim",
    "ראש פינה": "Rosh Pina", "חריש": "Harish", "עין השלושה": "Ein HaShlosha",
}
CITY_HE = {}
for _he, _en in CITY_EN.items():
    CITY_HE.setdefault(_en.lower(), _he)
CITY_HE.update({"akko": "עכו", "acre": "עכו", "tel aviv-jaffa": "תל אביב-יפו", "raanana": "רעננה",
                "beer sheva": "באר שבע", "be'er sheva": "באר שבע", "petach tikva": "פתח תקווה", "modiin": "מודיעין",
                "herzlia": "הרצליה", "zichron yaakov": "זכרון יעקב", "ein hashlosha": "עין השלושה"})
SETTLEMENT_WORDS = (("קיבוץ", "Kibbutz"), ("מושב", "Moshav"))


def city_names(city: str) -> tuple[str, str]:
    """(Hebrew, English) for a city or town as the site writes it: 'קיבוץ עין השלושה' -> ('קיבוץ עין השלושה',
    'Kibbutz Ein HaShlosha'), 'Haifa' -> ('חיפה', 'Haifa'). The other language is '' when we don't know it."""
    c = " ".join(str(city or "").split())
    if not c:
        return "", ""
    for he_word, en_word in SETTLEMENT_WORDS:
        rest = c[len(he_word):].strip() if c.startswith(he_word + " ") else \
            c[len(en_word):].strip() if c.lower().startswith(en_word.lower() + " ") else None
        if rest is not None:
            he_rest, en_rest = city_names(rest)
            return (f"{he_word} {he_rest}" if he_rest else "", f"{en_word} {en_rest}" if en_rest else "")
    if re.search(f"[{HEB}]", c):
        return c, CITY_EN.get(c, "")
    return CITY_HE.get(c.lower(), ""), c
_STREET_SUFFIX = (r"(?:(?i:street|avenue|road|boulevard|lane|court|place|highway|parkway|terrace|circle|plaza)"
                  r"|St|Ave|Rd|Blvd|Ln|Ct|Pl|Hwy|Pkwy)")
STREET_RE = re.compile(
    # English: number + capitalized street name + suffix ("120 Main Street"). No bare way/drive/sq/dr.
    rf"\b\d{{1,5}}[A-Za-z]?\s+(?:[NSEW]\.?\s+)?(?:[A-Z][\w'.-]*\s+){{1,4}}{_STREET_SUFFIX}\b\.?"
    # Hebrew: street / boulevard + name + number
    rf"|(?:רחוב|רח['׳.]|שדרות|שד['׳.])\s*[{HEB}\"'׳״\- ]{{2,30}}?\s?\d{{1,4}}(?!\d)"
    # Hebrew: kibbutz / industrial zone
    rf"|(?:קיבוץ|אזור התעשייה|אזור תעשייה|א\.ת\.?|פארק תעשיות|פארק התעשייה)\s+[{HEB}]{{2,}}(?:\s[{HEB}]{{2,}})?"
    # Hebrew bare address: name + number + comma, then a known city ("הרצל 15, תל אביב")
    rf"|{NOT_HEB_BEFORE}[{HEB}][{HEB}\"'׳״\-]+(?:\s[{HEB}\"'׳״\-]+){{0,2}}\s\d{{1,4}}[{HEB}]?\s*,"
    rf"[^\n]{{0,40}}?{NOT_HEB_BEFORE}(?:{_CITY_ALT}){NOT_HEB_AFTER}")
MAPS_RE = re.compile(
    r"google\.[a-z.]+/maps(?!/contrib)|maps\.google\.[a-z.]+|maps\.app\.goo\.gl|goo\.gl/maps|g\.page/"
    r"|waze\.com/(?:[a-z]{2}/)?(?:ul|live-map)|ul\.waze\.com|^waze://|maps\.apple\.com|bing\.com/maps", re.I)
# Trades that come to the customer list the towns they cover instead of a shop address.
SERVICE_AREA_RE = re.compile(
    r"\b(?:service areas?|areas? (?:we|that we) (?:serve|cover)|we (?:proudly )?serve|serving|proudly serving"
    r"|we cover|coverage area)\b"
    rf"|{NOT_HEB_BEFORE}(?:ו|ה|ב){{0,2}}(?:אזורי|אזור)\s+(?:ה)?(?:שירות|פעילות|עבודה|כיסוי)"
    r"|נותנים שירות ב|נותן שירות ב|משרתים את|עובדים ב(?:כל )?(?:אזור|ערים)|פריסה ארצית|בכל רחבי הארץ", re.I)
PO_BOX_RE = re.compile(r"\bP\.?\s?O\.?\s?Box\s*\d+|ת\.\s?ד\.?\s*\d+|תא דואר\s*\d+", re.I)
_CITY_RE = re.compile(rf"{NOT_HEB_BEFORE}[בול]?({_CITY_ALT}){NOT_HEB_AFTER}")


def find_cities(text: str) -> list[str]:
    """Known Israeli towns named in the text, in order, without duplicates."""
    return list(dict.fromkeys(m.group(1) for m in _CITY_RE.finditer(text)))


def service_area_towns(text: str) -> list[str]:
    """Towns listed right after a 'service area' phrase ('We serve Springfield, Shelbyville and Ogden',
    'אזורי שירות: רעננה, כפר סבא, הרצליה')."""
    towns: list[str] = []
    for m in SERVICE_AREA_RE.finditer(text):
        window = re.split(r"(?<=[.!?])\s", text[m.end(): m.end() + 220])[0]    # this sentence only
        found = find_cities(window)
        if not found:     # English: capitalised names separated by commas / 'and'
            found = re.findall(r"(?<![\w.])([A-Z][a-z]+(?:\s[A-Z][a-z]+)?)(?=\s*(?:,|\band\b|&|\.|$))", window)
            found = [f for f in found if f.lower() not in {"we", "our", "call", "the", "and", "contact"}]
        towns += found
    return list(dict.fromkeys(towns))[:20]

# --- services
SERVICE_RE = re.compile(
    r"\b(?:our services|services|what we do|our work|our products|products|pricing|prices|price list|menu"
    r"|treatments|practice areas|areas of practice|specialties|specialities|catalog(?:ue)?)\b"
    # "שירותים" also means restrooms: only "השירותים"/"ושירותים" count, not "לשירותים" ("for the restroom").
    rf"|{NOT_HEB_BEFORE}[הו]{{0,2}}(?:שירותים|שרותים|שירותינו|שרותינו){NOT_HEB_AFTER}"
    rf"|{NOT_HEB_BEFORE}[הו]?(?:שירותי|שרותי)\s+[{HEB}]{{2,}}"                     # שירותי הדפסה
    rf"|{NOT_HEB_BEFORE}[הובלמש]{{0,2}}(?:מוצרים|מוצרינו|קטלוג|מחירון|תפריט|טיפולים|התמחויות|התמחות){NOT_HEB_AFTER}"
    r"|תחומי\s+(?:ה)?(?:עיסוק|התמחות|פעילות|עשייה)|מה אנחנו עושים", re.I)
SERVICE_EXCLUDE_RE = re.compile(
    r"terms\s+(?:of\s+)?services?|service\s+areas?|customer\s+service|(?:main|navigation|mobile|toggle|open"
    r"|close)\s+menu|menu\s+toggle|skip to (?:menu|content)"
    r"|תפריט\s+(?:ניווט|ראשי|נגישות)|(?:פתח|סגור|פתיחת|סגירת)\s+תפריט|תנאי\s+(?:שימוש|שירות)"
    r"|שירות(?:י)?\s+(?:ה)?לקוחות|שירותי\s+נגישות", re.I)


def is_service_label(s: str) -> bool:
    return bool(SERVICE_RE.search(SERVICE_EXCLUDE_RE.sub(" ", s)))


def is_service_path(url: str) -> bool:
    """A URL whose path segment STARTS with a services word (/services, /our-services, /שירותים, /תחומי-עיסוק).
    Words in the middle don't count: '/sliding-door-לשירותים' is a door for the restroom, not a services page."""
    for seg in unquote(urlsplit(url).path).split("/"):
        seg = re.sub(r"[-_+]+", " ", seg).strip().lower()
        if seg and not SERVICE_EXCLUDE_RE.search(seg) and SERVICE_PATH_RE.match(seg):
            return True
    return False


SERVICE_PATH_RE = re.compile(
    r"(?:our\s+|ה)?(?:services?|products?|menu|pricing|prices?|price\s+list|treatments?|practice\s+areas?"
    r"|areas of practice|catalog(?:ue)?|what we do|שירותים|שרותים|שירותינו|שרותינו|מוצרים|מוצרינו|קטלוג|מחירון"
    r"|תפריט|טיפולים|תחומי\s+(?:ה)?(?:עיסוק|התמחות|פעילות)|התמחויות)(?:\s|$)", re.I)

# --- products and catalogs (a shop's or manufacturer's 'services' are its products)
PRODUCT_PATH_RE = re.compile(
    r"(?:^|/)(?:products?|product-category|product-categories|shop|store|catalog(?:ue)?|collections?|brands?"
    r"|items?|מוצרים|מוצר|קטלוג|חנות|מותגים|קטגוריה)(?:/|$)", re.I)
PRODUCT_SCHEMA_TYPES = {"Product", "ProductGroup", "ProductModel", "Offer", "AggregateOffer", "OfferCatalog",
                        "IndividualProduct", "ProductCollection"}
ECOMMERCE_RE = re.compile(
    r"woocommerce|add_to_cart|add-to-cart|data-product_id|cdn\.shopify\.com|ShopifyAnalytics"
    r"|wixstores|wix-stores|\"productPageApp\"|ecwid|snipcart|הוסף לסל|הוספה לסל|הוספה לעגלה", re.I)
# First path segments that are never a catalog: blogs, languages, system folders.
NOT_CATALOG_SEGMENT_RE = re.compile(
    r"^(?:blog|blogs|post|posts|news|article|articles|magazine|press|events?|tag|tags|author|authors|page|feed"
    r"|category|wp-[\w-]+|cdn-cgi|search|account|cart|checkout|[a-z]{2}(?:[-_][a-z]{2})?|בלוג|מאמרים|כתבות"
    r"|מגזין|חדשות|תגית)$", re.I)


def catalog_sections(urls: Iterable[str], home_url: str) -> dict[str, list[str]]:
    """First path segment -> distinct deeper same-site URLs under it, for segments with 2+ such URLs.
    Several pages under one folder (/main/binders, /main/paper; /brands/x, /brands/y; /דלתות-פנים/x)
    usually means a catalog of products, categories or brands."""
    out: dict[str, dict[str, str]] = {}
    for u in urls:
        if not same_site(u, home_url):
            continue
        segs = [s for s in unquote(urlsplit(u).path).split("/") if s]
        if len(segs) < 2 or NOT_CATALOG_SEGMENT_RE.match(segs[0]) or EXCLUDE_PAGE_RE.search("/".join(segs)):
            continue
        out.setdefault(segs[0], {})[url_key(u)] = u
    return {seg: list(v.values()) for seg, v in out.items() if len(v) >= 2}


# --- reviews
REVIEW_HEADING_RE = re.compile(
    r"\b(?:testimonials?|reviews?|customer reviews|kind words|what (?:our )?(?:customers|clients|patients|people)"
    r" (?:say|are saying))\b"
    rf"|המלצות(?:\s+(?:של\s+)?(?:לקוחות|מטופלים|מטופלות|הורים|תלמידים|גולשים))?(?!\s+ל)"
    r"|ביקורות|לקוחות\s+(?:ממליצים|משתפים|מספרים)|ממליצים עלינו|מה (?:אומרים|כותבים) עלינו"
    r"|מה (?:הלקוחות|המטופלים)(?: שלנו)? (?:אומרים|מספרים)|חוות דעת\s+(?:של\s+)?(?:לקוחות|מטופלים|גולשים)", re.I)
REVIEW_TEXT_RE = re.compile(
    r"\bbased on [1-9][\d,]* reviews\b|\b[1-5][.,]\d\s*(?:/\s*5|out of 5)\b|\b[1-9][\d,]* (?:google |facebook "
    r"|customer |verified )?reviews\b|★{3,}|⭐{3,}|מבוסס על [1-9][\d,]* (?:ביקורות|חוות דעת)"
    r"|[1-9][\d,]* ביקורות", re.I)
REVIEW_CLASS_RE = re.compile(
    r"testimonial|star-?rating|rating-?stars|stars-?rating|rpi-stars|wp-google-|grw-|trustindex|ti-widget"
    r"|elfsight|eapps-google|yotpo|jdgm|judgeme|stamped-|trustpilot|google-?reviews?|reviews?-?widget"
    r"|reviews?-?slider", re.I)
REVIEW_EMBED_RE = re.compile(
    r"trustindex\.io|elfsight|trustpilot|embedsocial|sociablekit|reviewsonmywebsite|featurable|yotpo"
    r"|judge\.me|stamped\.io|birdeye|widget\.reviews\.io|facebook\.com/plugins/.*review", re.I)

# --- FAQ
FAQ_HEADING_RE = re.compile(
    r"\bfaqs?\b|frequently asked|common questions|questions\s*(?:and|&)\s*answers|\bq\s?&\s?a\b"
    r"|שאלות\s+נפוצות|שאלות\s*(?:ו|&)\s*תשובות|ש[\"״]ת", re.I)
FAQ_URL_RE = re.compile(r"faq|questions|q-?and-?a|שאלות", re.I)
FAQ_NOT_A_QUESTION_RE = re.compile(
    r"newsletter|subscribe|sign up|mailing list|get (?:our )?updates|stay (?:updated|in touch)"
    r"|^(?:have |got |any )?(?:more )?questions\s*\?$|need help\s*\?$|ready to\b"
    r"|ניוזלטר|דיוור|הרשמ|להירשם|להתעדכן|עדכונים|רוצים לקבל|השאירו פרטים|השאר פרטים|יש לכם שאלות"
    r"|צריכים עזרה|צריכים הכוונה|זקוקים להכוונה|רוצים לשמוע עוד", re.I)
QUESTION_TAGS = ["h2", "h3", "h4", "h5", "h6", "summary", "dt", "button", "strong", "b"]
QUESTION_CLASS_RE = re.compile(r"question|faq|accordion|toggle|tab-title", re.I)
HEADING_TAGS = {"h1", "h2", "h3", "h4", "h5", "h6"}

# --- bot checks, blocks and placeholders
CHALLENGE_TITLE_RE = re.compile(
    r"^\s*(?:just a moment|attention required|checking your browser|please wait|one moment, please"
    r"|making sure you(?:'|’)?re not a bot|oh noes|access denied|verify(?:ing)? (?:that )?you are (?:a )?human"
    r"|are you a robot|security check|ddos-guard|pardon our interruption|request rejected|bot verification"
    r"|human verification|you have been blocked)", re.I)
CHALLENGE_MARKERS = [
    ("Anubis", re.compile(r"anubis_challenge|anubis_version|/\.within\.website/|Protected by <a[^>]*>Anubis", re.I)),
    ("Cloudflare", re.compile(r"cf-browser-verification|_cf_chl_opt|cf_chl_|cf-error-details|cf-challenge"
                              r"|Cloudflare Ray ID", re.I)),
    ("Sucuri", re.compile(r"Sucuri WebSite Firewall|sucuri\.net/privacy-policy", re.I)),
    ("Imperva", re.compile(r"_Incapsula_Resource|Incapsula incident ID", re.I)),
    ("SiteGround", re.compile(r"sgcaptcha", re.I)),
    ("DDoS-Guard", re.compile(r"ddos-guard", re.I)),
    ("Imunify360", re.compile(r"imunify360", re.I)),
    ("Wordfence", re.compile(r"generated by Wordfence|Wordfence.{0,80}blocked", re.I)),
    ("Akamai", re.compile(r"errors\.edgesuite\.net|Reference&#32;&#35;", re.I)),
]
CHALLENGE_TEXT_RE = re.compile(
    r"not a bot|verify you are human|checking (?:if the site connection is secure|your browser)"
    r"|enable javascript and cookies to continue|access denied|you have been blocked|request blocked", re.I)
PLACEHOLDER_RE = re.compile(
    r"launching soon|coming soon|under construction|(?:site|website) is (?:currently )?under maintenance"
    r"|maintenance mode|we'?ll be back soon|this domain (?:is|may be) for sale|domain parking|future home of"
    r"|האתר (?:נמצא )?ב(?:בנייה|בניה|שיפוצים|תחזוקה)|אתר בבנייה|אתר בבניה|האתר יעלה בקרוב|בקרוב באוויר"
    r"|עובדים על האתר", re.I)


# --------------------------------------------------------------------------- data

class AuditError(Exception):
    """The audit can't start, e.g. the URL isn't a web address."""


@dataclass
class Page:
    url: str
    status: int
    headers: CaseInsensitiveDict
    soup: BeautifulSoup
    text: str
    html: str = ""
    content_type: str = ""
    elapsed: float = 0.0
    fetched_as: str = ""          # "" = our normal visit, else the crawler we simulated
    memo: dict = field(default_factory=dict, repr=False, compare=False)   # per-page results of slow scans

    @property
    def words(self) -> int:
        return len(self.text.split())

    @property
    def title(self) -> str:
        t = self.soup.title
        return re.sub(r"\s+", " ", t.get_text(" ", strip=True)) if t else ""


@dataclass
class Fetched:
    """One HTTP response (or the error instead of one)."""
    url: str
    final_url: str = ""
    status: int | None = None
    headers: CaseInsensitiveDict = field(default_factory=CaseInsensitiveDict)
    body: bytes = b""
    content_type: str = ""
    error: str = ""               # plain-language network / SSL error
    error_kind: str = ""          # ssl | timeout | connection | redirects | invalid | other
    skipped: str = ""             # why the body wasn't downloaded (not HTML)
    elapsed: float = 0.0
    truncated: bool = False


@dataclass
class FetchIssue:
    url: str
    problem: str                  # plain language
    status: int | None = None
    source: str = ""              # "menu link", "sitemap", "homepage"
    label: str = ""               # the link text, if any


@dataclass
class TextFile:
    url: str
    status: int | None = None
    text: str = ""
    error: str = ""
    content_type: str = ""


@dataclass
class SitemapInfo:
    declared: list = field(default_factory=list)     # Sitemap: lines in robots.txt
    tried: list = field(default_factory=list)        # [{"url", "status", "problem"}]
    url: str = ""                                    # the working sitemap, if any
    ok: bool = False
    loc_count: int = 0
    other_hosts: list = field(default_factory=list)  # hosts in <loc> that aren't this site
    page_urls: list = field(default_factory=list)    # same-site page URLs listed


@dataclass
class CrawlerView:
    bot: str
    purpose: str
    ua: str
    status: int | None = None
    final_url: str = ""
    error: str = ""
    page: Page | None = None


@dataclass
class SiteSnapshot:
    """Everything crawl() downloaded. run_checks() reads only this, so it needs no network."""
    requested_url: str
    home: Page | None = None              # the homepage we audit (may be an error / bot-check page)
    home_error: str = ""                  # why there's no homepage at all (network / SSL error)
    normal_home: Page | None = None       # the homepage as our normal visit saw it
    normal_error: str = ""
    audited_as: str = ""                  # "" or the crawler whose (fuller) view we audited
    pages: list = field(default_factory=list)          # usable pages, homepage first
    crawler_views: list = field(default_factory=list)  # [CrawlerView]
    robots: TextFile | None = None
    sitemap: SitemapInfo = field(default_factory=SitemapInfo)
    llms_found: bool | None = None
    fetch_errors: list = field(default_factory=list)   # [FetchIssue]
    broken_links: list = field(default_factory=list)   # [FetchIssue] (4xx)
    links_followed: int = 0
    notes: list = field(default_factory=list)


@dataclass
class Check:
    id: str
    title: str            # plain-language name of the thing being checked
    status: str           # "pass" | "warn" | "fail" | "info" | "unknown" (couldn't check; not scored)
    weight: int           # importance for the score; 0 = informational only
    found: str            # what we actually saw
    why: str = ""         # why it matters to AI assistants
    fix: str = ""         # what the owner should do
    snippet: str = ""     # optional ready-to-paste fix
    base_status: str = ""     # the verdict before the business-type profile was applied
    profile_note: str = ""    # why the profile made this check 'info' (e.g. "Matters less for ...")
    he: dict = field(default_factory=dict)   # {"title", "found", "why", "fix"} in Hebrew (like Fix.he)


@dataclass
class AuditResult:
    url: str
    domain: str
    scanned_at: str
    pages: list = field(default_factory=list)
    crawlers: list = field(default_factory=list)
    crawler_views: list = field(default_factory=list)
    problems: list = field(default_factory=list)     # pages we couldn't check / broken links
    problem: dict | None = None                      # site-wide problem: {"kind", "message"}
    audited_as: str = ""
    notes: list = field(default_factory=list)
    notes_he: list = field(default_factory=list)     # the same notes in Hebrew
    profile: dict = field(default_factory=dict)      # {"id", "label", "source", "reason"}
    language: str = ""                               # the site's main language: "he" or "en"
    platform: dict = field(default_factory=dict)     # {"id", "name", "seo_plugin", "evidence"}
    checks: list = field(default_factory=list)
    fixes: list = field(default_factory=list)        # [geo_fixes.Fix], ranked by impact x ease
    score: int | None = 0
    business: dict = field(default_factory=dict)     # name, category, city ... (see business_summary)


# ------------------------------------------------------------------- URL helpers

def host_of(url: str) -> str:
    try:
        h = urlsplit(url).hostname or ""
    except ValueError:
        return ""
    return h.lower().removeprefix("www.")


def same_site(a: str, b: str) -> bool:
    ha, hb = host_of(a), host_of(b)
    return bool(ha) and ha == hb


def origin(url: str) -> str:
    p = urlsplit(url)
    return f"{p.scheme}://{p.netloc}"


def clean_link(base_url: str, href: str) -> str | None:
    """Absolute http(s) URL without fragment or query, or None for mailto:, broken hrefs etc."""
    href = (href or "").strip()
    if not href or href.startswith(("#", "mailto:", "tel:", "javascript:", "sms:", "whatsapp:", "data:")):
        return None
    try:
        url = urldefrag(urljoin(base_url, href))[0]
        p = urlsplit(url)
        p.port  # noqa: B018 - raises ValueError for a bad port
    except ValueError:
        return None
    if p.scheme not in ("http", "https") or not p.hostname:
        return None
    return urlunsplit((p.scheme, p.netloc, p.path or "/", "", ""))


def url_key(url: str) -> str:
    """Identity of a page for de-duplication: no www, scheme, query, case or trailing slash."""
    try:
        p = urlsplit(url)
    except ValueError:
        return url
    path = unquote(p.path).rstrip("/").lower() or "/"
    return host_of(url) + path


def normalize_start_url(url: str) -> tuple[str, bool]:
    """('https://example.com/', bare) where bare means the user typed no scheme."""
    url = (url or "").strip()
    if not url:
        raise AuditError("No website address given.")
    bare = not re.match(r"^[a-z][a-z0-9+.-]*://", url, re.I)
    if bare:
        url = "https://" + url
    try:
        p = urlsplit(url)
        p.port  # noqa: B018
    except ValueError as exc:
        raise AuditError(f"'{url}' isn't a valid web address ({exc}).") from exc
    if p.scheme.lower() not in ("http", "https"):
        raise AuditError(f"'{url}' isn't a web address (it should start with http:// or https://).")
    if not p.hostname or "." not in p.hostname and p.hostname != "localhost":
        raise AuditError(f"'{url}' isn't a valid web address.")
    return urlunsplit((p.scheme.lower(), p.netloc, p.path or "/", p.query, "")), bare


# ------------------------------------------------------------------------ fetching

def _error_text(exc: Exception) -> tuple[str, str]:
    if isinstance(exc, requests.exceptions.SSLError):
        return "ssl", "the site's security certificate (SSL) didn't work"
    if isinstance(exc, requests.exceptions.Timeout):
        return "timeout", f"the site didn't answer within {TIMEOUT} seconds"
    if isinstance(exc, requests.exceptions.TooManyRedirects):
        return "redirects", "the address redirects in a loop"
    if isinstance(exc, requests.exceptions.ConnectionError):
        return "connection", "we couldn't connect (the address may not exist or the server is down)"
    if isinstance(exc, (requests.exceptions.InvalidURL, requests.exceptions.MissingSchema, ValueError)):
        return "invalid", "the link address is malformed"
    return "other", f"{type(exc).__name__}: {exc}"


def _looks_html_type(ctype: str) -> bool:
    c = ctype.lower()
    return not c or "html" in c


def http_get(session, url: str, ua: str = USER_AGENT, html_only: bool = False,
             max_bytes: int = MAX_BYTES) -> Fetched:
    """GET with redirects, streaming and a size cap. Never raises for network problems."""
    out = Fetched(url=url)
    start = time.time()
    headers = {"User-Agent": ua, "Accept-Language": ACCEPT_LANGUAGE}
    try:
        r = session.get(url, headers=headers, timeout=TIMEOUT, allow_redirects=True, stream=True)
    except Exception as exc:  # noqa: BLE001 - any network failure becomes a reported problem
        out.error_kind, out.error = _error_text(exc)
        return out
    try:
        out.final_url = r.url or url
        out.status = r.status_code
        out.headers = CaseInsensitiveDict(r.headers or {})
        out.content_type = out.headers.get("Content-Type", "")
        if html_only and not _looks_html_type(out.content_type):
            out.skipped = f"not a web page ({out.content_type})"
            return out
        chunks, total = [], 0
        for chunk in r.iter_content(65536):
            if not chunk:
                continue
            chunks.append(chunk)
            total += len(chunk)
            if total >= max_bytes:
                out.truncated = True
                break
        out.body = b"".join(chunks)[:max_bytes]
    except Exception as exc:  # noqa: BLE001
        out.error_kind, out.error = _error_text(exc)
    finally:
        out.elapsed = time.time() - start
        try:
            r.close()
        except Exception:  # noqa: BLE001
            pass
    return out


def decode_html(body: bytes, content_type: str = "") -> str:
    m = re.search(r"charset=[\"']?([\w.:-]+)", content_type or "", re.I)
    text = None
    if m:
        try:
            text = body.decode(m.group(1), errors="replace")
        except LookupError:
            text = None
    if text is None:
        text = UnicodeDammit(body, is_html=True).unicode_markup
        if text is None:
            text = body.decode("utf-8", errors="replace")
    return text.replace("\x00", "")


_SKIP_TEXT_TAGS = {"script", "style", "noscript", "template", "svg", "iframe", "title", "object", "canvas"}


def visible_text(soup: BeautifulSoup) -> str:
    """Text a reader (or a crawler that doesn't run JavaScript) sees, as one line."""
    out: list[str] = []
    stack = list(reversed(soup.contents))
    while stack:
        node = stack.pop()
        if isinstance(node, Tag):
            if node.name not in _SKIP_TEXT_TAGS:
                stack.extend(reversed(node.contents))
        elif type(node) is NavigableString:     # skips comments, doctype, script/style strings
            s = node.strip()
            if s:
                out.append(s)
    return re.sub(r"\s+", " ", " ".join(out)).strip()


def parse_page(url: str, status: int, headers, body: bytes, content_type: str = "",
               elapsed: float = 0.0, fetched_as: str = "") -> Page:
    """Pure: turn a response into a Page (decodes the page's own charset, drops NUL characters)."""
    markup = decode_html(body, content_type)
    soup = BeautifulSoup(markup, "html.parser")
    return Page(url=url, status=status, headers=CaseInsensitiveDict(headers or {}), soup=soup,
                text=visible_text(soup), html=markup, content_type=content_type, elapsed=elapsed,
                fetched_as=fetched_as)


def _page_from(f: Fetched, fetched_as: str = "") -> Page | None:
    if f.error or f.skipped or f.status is None:
        return None
    return parse_page(f.final_url, f.status, f.headers, f.body, f.content_type, f.elapsed, fetched_as)


def fetch_text_file(session, url: str) -> TextFile:
    f = http_get(session, url)
    tf = TextFile(url=url, status=f.status, error=f.error, content_type=f.content_type)
    if not f.error:
        tf.text = f.body.decode("utf-8", errors="replace").lstrip("\ufeff").replace("\x00", "")
    return tf


# ---------------------------------------------------------- page classification

def detect_challenge(page: Page) -> str | None:
    """'Anubis', 'Cloudflare', ... or 'bot check' when the page is a bot check / block page.
    Cached per page: the vendor scan reads the whole HTML (megabytes on Wix) and is asked many times."""
    if "challenge" not in page.memo:
        title_hit = bool(CHALLENGE_TITLE_RE.search(page.title))
        words = page.words
        vendor = None
        if title_hit or words < 300:          # a long page with a normal title is never a bot check
            vendor = next((name for name, rx in CHALLENGE_MARKERS if rx.search(page.html)), None)
        if title_hit:
            found = vendor or "bot check"
        elif vendor:
            found = vendor
        elif words < 120 and CHALLENGE_TEXT_RE.search(page.text):
            found = "bot check"
        else:
            found = None
        page.memo["challenge"] = found
    return page.memo["challenge"]


def detect_placeholder(page: Page) -> str | None:
    """The placeholder phrase ('Launching Soon', 'האתר בבנייה') when the page is a parked/placeholder page."""
    m = PLACEHOLDER_RE.search(page.title)
    if m and page.words < 400:
        return m.group()
    if page.words < 250:
        m = PLACEHOLDER_RE.search(page.text)
        if m:
            return m.group()
    return None


def firewall_vendor(headers) -> str:
    h = CaseInsensitiveDict(headers or {})
    server = h.get("Server", "").lower()
    if "cloudflare" in server or "CF-Ray" in h:
        return "Cloudflare"
    if "X-Sucuri-ID" in h or "sucuri" in server:
        return "Sucuri"
    if "X-Iinfo" in h or "incap" in h.get("Set-Cookie", "").lower():
        return "Imperva"
    if "akamai" in server:
        return "Akamai"
    if "X-Amz-Cf-Id" in h:
        return "Amazon CloudFront"
    return ""


def find_noindex(page: Page) -> str | None:
    """The tag or header that hides the page from search engines ('noindex' or 'none'), if any."""
    names = {"robots", "googlebot", "bingbot"} | {b.lower() for b in SEARCH_CRAWLERS}
    for tag in page.soup.find_all("meta", attrs={"name": True}):
        name = str(tag.get("name", "")).strip().lower()
        content = str(tag.get("content") or "")
        if name in names and {"noindex", "none"} & set(re.split(r"[\s,]+", content.lower())):
            return f'<meta name="{name}" content="{content}">'
    hdr = page.headers.get("X-Robots-Tag", "")
    if hdr and {"noindex", "none"} & set(re.split(r"[\s,:]+", hdr.lower())):
        return f"X-Robots-Tag: {hdr}"
    return None


# --------------------------------------------------------------------- robots.txt

@dataclass
class RobotsGroup:
    agents: list
    rules: list            # [(allow: bool, pattern: str)]


def parse_robots(text: str) -> tuple[list[RobotsGroup], list[str]]:
    """RFC 9309 parser. Returns (groups, sitemap URLs). Tolerates a BOM, CR line ends and comments."""
    groups: list[RobotsGroup] = []
    sitemaps: list[str] = []
    current: RobotsGroup | None = None
    in_agent_run = False
    for line in re.split(r"\r\n|\r|\n", (text or "").lstrip("\ufeff")):
        line = line.split("#", 1)[0].strip()
        if ":" not in line:
            continue
        key, _, value = line.partition(":")
        key = re.sub(r"[\s_]", "-", key.strip().lower())
        value = value.strip()
        if key in ("user-agent", "useragent"):
            if current is None or not in_agent_run:
                current = RobotsGroup([], [])
                groups.append(current)
            current.agents.append(value)
            in_agent_run = True
        elif key in ("allow", "disallow", "dissallow", "dissalow", "disalow"):
            if current is not None:
                current.rules.append((key == "allow", value))
            in_agent_run = False
        elif key in ("sitemap", "site-map"):
            if value:
                sitemaps.append(value)
    return groups, sitemaps


def _agent_token(s: str) -> str:
    m = re.match(r"[A-Za-z_-]+", s.strip())
    return m.group().lower() if m else s.strip().lower()


def robots_rules_for(groups: list[RobotsGroup], agent: str) -> list:
    """Rules of every group naming this crawler's product token exactly (case-insensitive);
    otherwise the '*' groups. 'Applebot' does not match 'Applebot-Extended', nor 'Google' 'Googlebot'."""
    token = agent.lower()
    matched = [g for g in groups if any(a.strip() != "*" and _agent_token(a) == token for a in g.agents)]
    if not matched:
        matched = [g for g in groups if any(a.strip() == "*" for a in g.agents)]
    return [r for g in matched for r in g.rules]


def _encode_path(s: str) -> str:
    s = quote(s, safe="/?=&%:@!$'()*+,;-._~[]")
    return re.sub(r"%[0-9a-f]{2}", lambda m: m.group().upper(), s)


def _pattern_matches(pattern: str, path: str) -> bool:
    anchored = pattern.endswith("$")
    body = _encode_path(pattern[:-1] if anchored else pattern)
    rx = "".join(".*" if ch == "*" else re.escape(ch) for ch in body)
    return re.match(rx + ("$" if anchored else ""), path, re.S) is not None


def robots_allows(rules: list, url_or_path: str) -> bool:
    """RFC 9309 matching: '*' wildcards, '$' end anchor, longest match wins, Allow wins a tie."""
    if url_or_path.startswith(("http://", "https://")):
        p = urlsplit(url_or_path)
        path = (p.path or "/") + (f"?{p.query}" if p.query else "")
    else:
        path = url_or_path or "/"
    path = _encode_path(path)
    best: tuple[int, bool] | None = None
    for allow, pattern in rules:
        if not pattern or not _pattern_matches(pattern, path):
            continue
        n = len(_encode_path(pattern))
        if best is None or n > best[0] or (n == best[0] and allow):
            best = (n, allow)
    return True if best is None else best[1]


def robots_state(robots: TextFile | None) -> str:
    """'ok' (rules apply), 'missing' (4xx: no restrictions), 'server_error' (5xx: crawlers treat the
    whole site as disallowed) or 'unknown' (we couldn't fetch it)."""
    if robots is None or robots.error or robots.status is None:
        return "unknown"
    if 200 <= robots.status < 300:
        return "ok"
    if 400 <= robots.status < 500:
        return "missing"
    if robots.status >= 500:
        return "server_error"
    return "unknown"


# ------------------------------------------------------------------------ sitemap

LOC_RE = re.compile(r"<(?:\w+:)?loc>\s*(?:<!\[CDATA\[)?\s*(.*?)\s*(?:\]\]>)?\s*</(?:\w+:)?loc>", re.I | re.S)


def analyze_sitemap(body: bytes) -> tuple[str, list[str]]:
    """('urlset' | 'sitemapindex' | '', locs). Judged by the body, not the Content-Type."""
    if body[:2] == b"\x1f\x8b":
        try:
            body = gzip.decompress(body)
        except OSError:
            return "", []
    text = body.decode("utf-8", errors="replace").lstrip("\ufeff \r\n\t")
    m = re.search(r"<(?:\w+:)?(urlset|sitemapindex)\b", text[:5000], re.I)
    if not m:
        return "", []
    return m.group(1).lower(), [html.unescape(x) for x in LOC_RE.findall(text)]


def inspect_sitemap(session, base: str, declared: list[str]) -> SitemapInfo:
    info = SitemapInfo(declared=list(declared))
    defaults = [base + "/sitemap.xml", base + "/sitemap_index.xml"]
    candidates = list(dict.fromkeys(declared[:3]))
    tried_defaults = False
    i = 0
    while i < len(candidates) or not tried_defaults:
        if i >= len(candidates):
            candidates += [d for d in defaults if d not in candidates]
            tried_defaults = True
            if i >= len(candidates):
                break
        url = candidates[i]
        i += 1
        f = http_get(session, url)
        entry = {"url": url, "status": f.status, "problem": ""}
        info.tried.append(entry)
        if f.error:
            entry["problem"] = f"doesn't load: {f.error}"
            continue
        if f.status != 200:
            entry["problem"] = f"returns HTTP {f.status}"
            continue
        kind, locs = analyze_sitemap(f.body)
        if not kind:
            entry["problem"] = "isn't an XML sitemap"
            continue
        if not locs:
            entry["problem"] = "lists no pages"
            continue
        same = [u for u in locs if same_site(u, base)]
        other = sorted({host_of(u) for u in locs if not same_site(u, base)} - {""})
        if len(same) < len(locs) / 2:
            entry["problem"] = f"lists pages on another domain ({', '.join(other[:3])})"
            info.other_hosts = sorted(set(info.other_hosts) | set(other))
            continue
        info.ok, info.url, info.loc_count = True, url, len(locs)
        if kind == "urlset":
            info.page_urls = same[:200]
        else:   # sitemap index: read one child sitemap (pages first) to fill the page budget
            child = next((u for u in same if re.search(r"page", u, re.I)), same[0])
            cf = http_get(session, child)
            if not cf.error and cf.status == 200:
                ck, clocs = analyze_sitemap(cf.body)
                if ck == "urlset":
                    info.page_urls = [u for u in clocs if same_site(u, base)][:200]
        break
    return info


# ------------------------------------------------------------- key-page selection

# Hebrew key words must start a word (after a ו/ה/ב/ל/מ/ש prefix): 'שרות' (services) is inside 'כשרות'
# (kashrut), and a kosher page took the services slot of the crawl. English words match anywhere.
_KEY_PAGE_RES = {t: re.compile("|".join(rf"{NOT_HEB_BEFORE}[והבלמש]{{0,2}}{re.escape(w)}" if re.search(f"[{HEB}]", w)
                                        else re.escape(w) for w in words))
                 for t, words in KEY_PAGE_TYPES.items()}


def _link_types(label: str) -> set[str]:
    low = label.lower()
    return {t for t, rx in _KEY_PAGE_RES.items() if rx.search(low)}


def _usable_link(url: str, home_url: str) -> bool:
    if not same_site(url, home_url) or url_key(url) == url_key(home_url):
        return False
    path = unquote(urlsplit(url).path)
    return not (FILE_EXT_RE.search(path) or EXCLUDE_PAGE_RE.search(path))


def pick_key_pages(home: Page, limit: int, sitemap_urls: Iterable[str] = ()) -> list[tuple[str, str, str]]:
    """Up to `limit` (url, link text, source) to visit: one page per useful type first (contact,
    about, services, FAQ ...), then other matching links, then pages listed in the sitemap.
    Duplicate variants (www, trailing slash, ?utm=...) count once; terms/privacy/accessibility are skipped."""
    if limit <= 0:
        return []
    cands: dict[str, list] = {}      # key -> [url, text, types]
    for a in home.soup.find_all("a", href=True):
        url = clean_link(home.url, a["href"])
        if not url or not _usable_link(url, home.url):
            continue
        text = a.get_text(" ", strip=True)
        if EXCLUDE_PAGE_RE.search(text):
            continue
        types = _link_types(text + " " + unquote(urlsplit(url).path).replace("-", " "))
        entry = cands.setdefault(url_key(url), [url, text, set()])
        entry[2] |= types
        if not entry[1]:
            entry[1] = text
    chosen: list[tuple[str, str, str]] = []
    taken: set[str] = set()

    def take(key: str, url: str, text: str, source: str) -> None:
        if key not in taken and len(chosen) < limit:
            taken.add(key)
            chosen.append((url, text, source))

    for t in KEY_PAGE_TYPES:
        for key, (url, text, types) in cands.items():
            if t in types and key not in taken:
                take(key, url, text, "menu link")
                break
    # one page from each of the two biggest catalog sections (products, categories, brands), which
    # often have image-only links that the link-text matching above can't see
    sections = catalog_sections([v[0] for v in cands.values()], home.url)
    for seg, urls in sorted(sections.items(), key=lambda kv: -len(kv[1]))[:2]:
        if not any(url_key(u) in taken for u in urls):
            u = urls[0]
            take(url_key(u), u, cands[url_key(u)][1], "catalog link")
    for key, (url, text, types) in sorted(cands.items(), key=lambda kv: -len(kv[1][2])):
        if types:
            take(key, url, text, "menu link")
    sm = []
    for u in sitemap_urls:
        u = clean_link(home.url, u)
        if u and _usable_link(u, home.url) and url_key(u) not in taken:
            sm.append(u)
    sm = list(dict.fromkeys(sm))
    sm.sort(key=lambda u: (-len(_link_types(unquote(urlsplit(u).path).replace("-", " "))),
                           urlsplit(u).path.rstrip("/").count("/")))
    for u in sm:
        take(url_key(u), u, "", "sitemap")
    return chosen


# --------------------------------------------------------------------- the crawl

def _explain_status(status: int, page: Page | None, headers) -> str:
    vendor = (detect_challenge(page) if page else None) or firewall_vendor(headers)
    by = f" ({vendor})" if vendor and vendor != "bot check" else ""
    if status in (401, 403, 429):
        return (f"the site refused the visit with HTTP {status}{by}. A firewall or bot protection is "
                "probably turning away automated visitors")
    if status == 404:
        return "the page wasn't found (HTTP 404)"
    if status >= 500:
        return f"the server returned an error (HTTP {status}){by}"
    return f"the site returned HTTP {status}{by}"


def _fetch_crawler_views(session, url: str) -> list[CrawlerView]:
    views = []
    for bot, purpose in SIMULATED_CRAWLERS.items():
        ua = crawler_ua(bot)
        f = http_get(session, url, ua=ua, html_only=True)
        v = CrawlerView(bot=bot, purpose=purpose, ua=ua, status=f.status, final_url=f.final_url,
                        error=f.error or f.skipped)
        v.page = _page_from(f, fetched_as=bot)
        views.append(v)
    return views


def _structure(p: Page) -> tuple[int, int, int]:
    return (p.words, len(p.soup.find_all("script", attrs={"type": re.compile(r"ld\+json", re.I)})),
            len(p.soup.find_all(["h1", "h2", "h3"])))


def _usable(p: Page | None) -> bool:
    return p is not None and p.status < 400 and not detect_challenge(p)


def is_richer(view: Page, normal: Page) -> bool:
    """True when a crawler view clearly carries more content than the normal visit (e.g. Wix serves
    bots a server-rendered page with the FAQ text and JSON-LD that browsers get via JavaScript)."""
    if not (_usable(view) and _usable(normal)):
        return False
    if '"isInSEO":true' in view.html and '"isInSEO":false' in normal.html:
        return True
    vw, vld, vh = _structure(view)
    nw, nld, nh = _structure(normal)
    return vw >= nw * 1.2 + 30 or vld > nld or vh >= nh + 3


def crawl(url: str, max_pages: int = DEFAULT_MAX_PAGES, session=None) -> SiteSnapshot:
    """All network I/O: homepage (normal visit and each simulated AI crawler), robots.txt, sitemap,
    up to max_pages-1 key pages and llms.txt. Problems are recorded, never raised."""
    start_url, bare = normalize_start_url(url)
    max_pages = max(1, int(max_pages))
    if session is None:
        session = requests.Session()
    snap = SiteSnapshot(requested_url=start_url)

    # 1. homepage, normal visit (fall back to http:// for a bare domain when https fails)
    f = http_get(session, start_url, html_only=True)
    if f.error and bare and start_url.startswith("https://"):
        alt = "http://" + start_url[len("https://"):]
        f2 = http_get(session, alt, html_only=True)
        if not f2.error:
            snap.notes.append(f"{start_url} didn't work ({f.error}), so we checked {alt} instead.")
            f = f2
    site_url = f.final_url or start_url
    if f.error:
        snap.normal_error = f"We couldn't load {start_url}: {f.error}."
    elif f.skipped:
        snap.normal_error = f"{start_url} isn't a web page ({f.content_type})."
    else:
        snap.normal_home = _page_from(f)
        if snap.normal_home and snap.normal_home.status >= 400:
            snap.normal_error = f"Your homepage: {_explain_status(f.status, snap.normal_home, f.headers)}."
    if f.final_url and not same_site(f.final_url, start_url):
        snap.notes.append(f"{start_url} redirects to {f.final_url}, so we checked that site.")
    base = origin(site_url)

    # 2. robots.txt and sitemap
    snap.robots = fetch_text_file(session, base + "/robots.txt")
    declared = parse_robots(snap.robots.text)[1] if robots_state(snap.robots) == "ok" else []
    snap.sitemap = inspect_sitemap(session, base, declared)

    # 3. the homepage as AI crawlers get it (honest UA), unless the site doesn't answer at all
    if not f.error:
        snap.crawler_views = _fetch_crawler_views(session, site_url)

    # 4. choose which homepage to audit
    home = snap.normal_home
    if not _usable(home):
        alt_view = next((v for v in snap.crawler_views if _usable(v.page)), None)
        if alt_view:
            home, snap.audited_as = alt_view.page, alt_view.bot
            snap.notes.append(f"Our normal visit was turned away, but a visit as {alt_view.bot} worked, "
                              "so we checked that version.")
    else:
        richer = next((v for v in snap.crawler_views if v.page and is_richer(v.page, home)), None)
        if richer:
            home, snap.audited_as = richer.page, richer.bot
            snap.notes.append(f"AI crawlers get a fuller version of your site than browsers do, so we "
                              f"checked the pages as {richer.bot} sees them.")
    snap.home = home
    if home is None:
        snap.home_error = snap.normal_error or "We couldn't load the homepage."
    if not _usable(home):
        snap.llms_found = None
        return snap
    snap.pages = [home]

    # 5. key pages
    ua = crawler_ua(snap.audited_as) if snap.audited_as else USER_AGENT
    seen = {url_key(home.url)}
    for link, text, source in pick_key_pages(home, max_pages - 1, snap.sitemap.page_urls):
        snap.links_followed += 1
        lf = http_get(session, link, ua=ua, html_only=True)
        if lf.error:
            snap.fetch_errors.append(FetchIssue(link, f"couldn't load: {lf.error}", None, source, text))
            continue
        if lf.final_url and not same_site(lf.final_url, home.url):
            snap.fetch_errors.append(FetchIssue(
                link, f"redirects to another site ({host_of(lf.final_url)}), so we didn't count it as yours",
                lf.status, source, text))
            continue
        if lf.status is not None and 400 <= lf.status < 500:
            snap.broken_links.append(FetchIssue(link, f"returns HTTP {lf.status}"
                                                + (" (page not found)" if lf.status in (404, 410) else ""),
                                                lf.status, source, text))
            continue
        if lf.status is not None and lf.status >= 500:
            snap.fetch_errors.append(FetchIssue(link, f"server error (HTTP {lf.status})", lf.status, source, text))
            continue
        if lf.skipped:
            snap.fetch_errors.append(FetchIssue(link, lf.skipped, lf.status, source, text))
            continue
        key = url_key(lf.final_url)
        if key in seen:
            continue
        page = _page_from(lf, fetched_as=snap.audited_as)
        if page is None:
            continue
        if detect_challenge(page):
            snap.fetch_errors.append(FetchIssue(link, "showed a bot-check page instead of content",
                                                lf.status, source, text))
            continue
        seen.add(key)
        snap.pages.append(page)

    # 6. llms.txt (experimental)
    lt = fetch_text_file(session, base + "/llms.txt")
    snap.llms_found = (lt.status == 200 and bool(lt.text.strip())
                       and not lt.text.lstrip().lower().startswith(("<!doctype", "<html")))
    return snap


# ------------------------------------------------------------------ structured data

def schema_types(item: dict) -> list[str]:
    t = item.get("@type") if isinstance(item, dict) else None
    vals = [t] if isinstance(t, str) else (t if isinstance(t, list) else [])
    return [re.split(r"[/:#]", x.strip())[-1] for x in vals if isinstance(x, str) and x.strip()]


def flatten_schema(data) -> list[dict]:
    out = []
    if isinstance(data, list):
        for d in data:
            out.extend(flatten_schema(d))
    elif isinstance(data, dict):
        if schema_types(data):
            out.append(data)
        for v in data.values():
            if isinstance(v, (dict, list)):
                out.extend(flatten_schema(v))
    return out


def is_local_business(t: str) -> bool:
    return t in LOCAL_BUSINESS_TYPES


def _load_jsonld(raw: str):
    raw = raw.strip()
    raw = re.sub(r"^(?:<!--|//\s*<!\[CDATA\[|<!\[CDATA\[)", "", raw).strip()
    raw = re.sub(r"(?:-->|//\s*\]\]>|\]\]>)$", "", raw).strip().rstrip(";")
    return json.loads(raw, strict=False)


def _microdata_value(el: Tag):
    if el.has_attr("itemscope"):
        return _microdata_item(el)
    for attr in ("content", "href", "src", "datetime", "value"):
        if el.has_attr(attr):
            return str(el[attr]).strip()
    return el.get_text(" ", strip=True)


def _microdata_item(scope: Tag) -> dict:
    types = [t.rstrip("/").split("/")[-1] for t in str(scope.get("itemtype", "")).split()]
    item: dict = {"@type": types[0] if len(types) == 1 else types}
    stack = list(scope.find_all(True, recursive=False))
    while stack:
        el = stack.pop(0)
        if el.has_attr("itemprop"):
            val = _microdata_value(el)
            for prop in str(el["itemprop"]).split():
                if prop in item:
                    item[prop] = (item[prop] if isinstance(item[prop], list) else [item[prop]]) + [val]
                else:
                    item[prop] = val
            if el.has_attr("itemscope"):
                continue
        if not el.has_attr("itemscope"):
            stack.extend(el.find_all(True, recursive=False))
    return item


def microdata_items(soup: BeautifulSoup) -> list[dict]:
    """Top-level schema.org microdata items as JSON-LD-like dicts (nested items become nested dicts)."""
    return [_microdata_item(el) for el in soup.find_all(attrs={"itemscope": True, "itemtype": True})
            if not el.has_attr("itemprop")]


@dataclass
class SchemaData:
    items: list
    types: set
    invalid: int
    biz_items: list
    merged: dict


def collect_schema(pages: list[Page]) -> SchemaData:
    items, types, invalid = [], set(), 0
    for p in pages:
        for tag in p.soup.find_all("script", attrs={"type": re.compile(r"ld\+json", re.I)}):
            raw = (tag.string or tag.get_text() or "").strip()
            if not raw:
                continue
            try:
                found = flatten_schema(_load_jsonld(raw))
            except (json.JSONDecodeError, ValueError, RecursionError):
                invalid += 1
                continue
            items.extend(found)
        items.extend(flatten_schema(microdata_items(p.soup)))
    for it in items:
        types.update(schema_types(it))
    biz = [it for it in items if any(is_local_business(t) for t in schema_types(it))]
    merged: dict = {}
    for it in biz:
        for k, v in it.items():
            if v not in (None, "", [], {}) and k not in merged:
                merged[k] = v
    return SchemaData(items, types, invalid, biz, merged)


def guess_business_name(home: Page) -> str:
    og = home.soup.find("meta", property="og:site_name")
    if og and og.get("content"):
        return str(og["content"]).strip()
    title = home.title
    return re.split(r"\s+[|\-–—:]\s+", title)[0] if title else ""


# ---------------------------------------------------------- business-type profiles

@dataclass(frozen=True)
class Profile:
    """How much each check matters for one kind of business."""
    id: str
    label: str                       # "B2B (manufacturer, wholesaler, importer)"
    noun: str                        # used in "Matters less for <noun>"
    weights: dict = field(default_factory=dict)       # overrides on WEIGHTS
    less: tuple = ()                 # checks that barely apply: reported as 'info', not scored
    products_count_as_services: bool = False          # product / catalog pages satisfy "services"
    service_area_counts_as_address: bool = False      # towns served / a map / PO box are enough
    organization_schema_ok: bool = False              # Organization data is the right type, not "generic"


PROFILES = {p.id: p for p in [
    Profile("general", "General business", "this kind of business"),
    Profile("local_shop", "Local shop (retail)", "a shop",
            weights={"hours": 8, "address": 8, "prices": 5, "reviews": 6},
            products_count_as_services=True),
    Profile("restaurant", "Restaurant (food, cafe, bakery)", "a restaurant or cafe",
            weights={"hours": 9, "address": 9, "phone": 8, "services": 7, "prices": 6, "reviews": 6, "faq": 3}),
    Profile("clinic", "Clinic (medical, dental, beauty)", "a clinic",
            weights={"hours": 9, "address": 9, "phone": 8, "services": 7, "reviews": 6},
            less=("prices",)),
    Profile("professional_service", "Professional service (lawyer, accountant, consultant)",
            "a professional service such as a law or accounting office",
            weights={"services": 9, "faq": 8, "address": 6, "reviews": 5, "hours": 3},
            less=("prices",)),
    Profile("home_service", "Home service (plumber, electrician, trades)", "a trades business that comes to you",
            weights={"phone": 9, "reviews": 7, "services": 7, "address": 6, "hours": 5, "prices": 5},
            service_area_counts_as_address=True),
    Profile("b2b", "B2B (manufacturer, wholesaler, importer)", "a B2B manufacturer or wholesaler",
            weights={"schema": 9, "faq": 8, "services": 8, "name_in_text": 7, "address": 5},
            less=("hours", "prices", "reviews"),
            products_count_as_services=True, organization_schema_ok=True),
]}

# schema.org types that settle the profile. "Weak" ones are parent types that SEO plugins pick by
# default (a door shop tagged HomeAndConstructionBusiness), so words on the page can outvote them.
SCHEMA_PROFILES = {
    "restaurant": {"FoodEstablishment", "Restaurant", "Bakery", "CafeOrCoffeeShop", "BarOrPub", "Brewery",
                   "Distillery", "FastFoodRestaurant", "IceCreamShop", "Winery"},
    "clinic": {"MedicalBusiness", "MedicalClinic", "Physician", "Dentist", "Optician", "Physiotherapy",
               "HealthAndBeautyBusiness", "BeautySalon", "DaySpa", "HairSalon", "NailSalon", "TattooParlor",
               "VeterinaryCare", "DiagnosticLab", "Dermatology", "Pediatric", "PlasticSurgery", "Podiatric",
               "PrimaryCare", "Psychiatric", "Optometric", "Hospital", "Pharmacy"},
    "professional_service": {"LegalService", "Attorney", "Notary", "AccountingService", "FinancialService",
                             "InsuranceAgency", "RealEstateAgent", "EmploymentAgency", "ProfessionalService"},
    "home_service": {"HomeAndConstructionBusiness", "Plumber", "Electrician", "HVACBusiness", "Locksmith",
                     "RoofingContractor", "GeneralContractor", "HousePainter", "MovingCompany"},
    "local_shop": {t for t in LOCAL_BUSINESS_TYPES if t.endswith("Store") and t != "WholesaleStore"}
                  | {"Store", "Florist", "PawnShop", "HobbyShop", "ShoppingCenter", "TireShop", "AutoDealer"},
    "b2b": {"WholesaleStore"},
}
WEAK_SCHEMA_TYPES = {"HomeAndConstructionBusiness", "ProfessionalService", "MedicalBusiness",
                     "HealthAndBeautyBusiness", "FinancialService"}

_KEYWORDS = {
    "restaurant": (
        ["restaurant", "cafe", "café", "coffee shop", "bakery", "bistro", "pizzeria", "brasserie", "patisserie",
         "diner", "eatery", "steakhouse", "food truck", "book a table", "our menu", "catering"],
        ["מסעדה", "מסעדת", "מסעדות", "בית קפה", "בית הקפה", "מאפייה", "מאפיית", "מאפיה", "קונדיטוריה", "פטיסרי",
         "ביסטרו", "פיצרייה", "פיצריה", "הזמנת שולחן", "הזמנת מקום", "תפריט אוכל", "תפריט המסעדה",
         "התפריט שלנו", "שף", "קייטרינג", "בית אוכל"]),
    "clinic": (
        ["clinic", "dental", "dentist", "dentistry", "orthodontist", "orthodontics", "physician", "doctor",
         "medical center", "physiotherapy", "physical therapy", "optometrist", "dermatologist", "dermatology",
         "beauty salon", "hair salon", "nail salon", "day spa", "veterinary", "patients"],
        ["מרפאה", "מרפאת", "מרפאות", "רופא", "רופאה", "רופאת", "רופאי", "רפואת שיניים", "שיניים", "דנטל",
         "אורתודונטיה", "יישור שיניים", "קליניקה", "קוסמטיקאית", "קוסמטיקה", "אסתטיקה", "מכון יופי", "מספרה",
         "ספא", "פיזיותרפיה", "וטרינר", "וטרינרית", "מטופלים", "מטופלות", "טיפולי פנים"]),
    "professional_service": (
        ["lawyer", "lawyers", "attorney", "attorneys", "law firm", "law office", "legal services", "accountant",
         "accountants", "accounting firm", "cpa", "bookkeeping", "tax advisor", "consultant", "consulting",
         "notary", "insurance agent", "insurance agency", "financial advisor", "architect", "practice areas"],
        ["עורך דין", "עורכת דין", "עורכי דין", 'עו"ד', "עו״ד", "משרד עורכי", "רואה חשבון", "רואת חשבון",
         "רואי חשבון", 'רו"ח', "רו״ח", "יועץ מס", "יועצי מס", "נוטריון", "סוכן ביטוח", "סוכנות ביטוח",
         "תכנון פיננסי", "אדריכל", "אדריכלית", "תחומי עיסוק", "ייצוג משפטי", "ליטיגציה"]),
    "home_service": (
        ["plumber", "plumbers", "plumbing", "electrician", "electricians", "electrical contractor", "hvac",
         "roofing", "roofer", "locksmith", "handyman", "general contractor", "renovation", "remodeling",
         "pest control", "house painter", "drain cleaning", "water heater", "service area", "service areas",
         "areas we serve", "emergency service"],
        ["אינסטלטור", "אינסטלציה", "חשמלאי", "חשמלאים", "מנעולן", "שיפוצים", "שיפוצניק", "הנדימן",
         "קבלן שיפוצים", "מיזוג אוויר", "טכנאי מזגנים", "הדברה", "מדביר", "איטום גגות", "צבעי",
         "הובלות", "אזורי שירות", "אזורי פעילות", "שירות חירום", "פתיחת סתימות", "דוד שמש"]),
    "b2b": (
        ["manufacturer", "manufacturers", "manufacturing", "wholesale", "wholesaler", "importer", "importers",
         "distributor", "distributors", "factory", "b2b", "oem", "private label", "bulk orders",
         "industrial supplier", "machining", "fabrication", "industries we serve"],
        ["יצרן", "יצרנית", "יצרנים", "יצרני", "ייצור", "מייצרת", "מייצרים", "מפעל", "מפעלים", "יבואן",
         "יבואנית", "יבואנים", "יבוא", "סיטונאי", "סיטונאות", "סיטונאית", "מפיץ", "מפיצים", "הפצה", "תעשייה",
         "תעשייתי", "הזמנות סיטונאיות", "כמויות גדולות"]),
    "local_shop": (
        ["shop", "store", "boutique", "add to cart", "buy now", "shop now", "free shipping", "in stock",
         "our collection", "new arrivals", "showroom"],
        ["חנות", "חנויות", "בוטיק", "הוסף לסל", "לרכישה", "קנו עכשיו", "משלוח חינם", "משלוחים", "במלאי",
         "מבחר", "קולקציה", "אולם תצוגה", "אולם התצוגה", "דגמים", "קונים", "לקנות"]),
}


def _keyword_re(word: str) -> re.Pattern:
    if HEB_LETTER_RE.search(word):      # Hebrew: allow prefix letters (ה, ו, ב, ל, מ, ש, כ)
        return re.compile(rf"{NOT_HEB_BEFORE}[והבלמשכ]{{0,2}}{re.escape(word)}{NOT_HEB_AFTER}")
    return re.compile(rf"(?<![\w-]){re.escape(word)}(?:s|es)?(?![\w-])", re.I)


HEB_LETTER_RE = re.compile(f"[{HEB}]")
PROFILE_KEYWORDS = {pid: [(w, _keyword_re(w)) for w in en + he] for pid, (en, he) in _KEYWORDS.items()}


def get_profile(profile) -> Profile:
    if isinstance(profile, Profile):
        return profile
    if profile not in PROFILES:
        raise AuditError(f"Unknown business type '{profile}'. Choose one of: {', '.join(PROFILES)}.")
    return PROFILES[profile]


# ------------------------------------------------------------------------- context

@dataclass
class Context:
    """Everything the checks share, computed once from a SiteSnapshot."""
    snap: SiteSnapshot
    home: Page | None
    pages: list
    problem: dict | None             # {"kind": unreachable|blocked|challenge|placeholder, "message"}
    all_text: str
    schema: SchemaData
    robots_state: str
    robots_groups: list
    crawler_access: list             # [{"bot", "purpose", "kind", "allowed": True/False/None, "note"}]
    tel_links: list
    whatsapp_links: list
    text_phones: list
    profile: Profile = field(default_factory=lambda: PROFILES["general"])
    profile_source: str = "default"  # chosen | detected | default
    profile_reason: str = ""
    cache: dict = field(default_factory=dict)       # values the checks share, computed on first use


def site_problem(snap: SiteSnapshot) -> dict | None:
    """{"kind", "message", "message_he"} for a site-wide problem, else None."""
    home = snap.home
    if home is None:
        msg = snap.home_error or "We couldn't load the homepage."
        return {"kind": "unreachable", "message": msg, "message_he": he_phrase(msg)}
    challenge = detect_challenge(home)
    if home.status >= 400:
        msg = snap.normal_error or f"Your homepage: {_explain_status(home.status, home, home.headers)}."
        return {"kind": "blocked", "message": msg, "message_he": he_phrase(msg)}
    if challenge:
        who = f" ({challenge})" if challenge != "bot check" else ""
        return {"kind": "challenge",
                "message": f"Your homepage shows a bot-check page{who} titled '{home.title or 'untitled'}' "
                           "instead of your content. We don't try to get past bot checks, and AI crawlers "
                           "generally can't either.",
                "message_he": f"דף הבית שלכם מציג דף בדיקת בוטים{who} בשם '{home.title or 'ללא שם'}' במקום התוכן. "
                              "אנחנו לא מנסים לעקוף בדיקות כאלה, ובדרך כלל גם סורקי AI לא מצליחים."}
    ph = detect_placeholder(home)
    if ph:
        return {"kind": "placeholder",
                "message": f"Your homepage is a placeholder page ('{ph}'), not a real website yet.",
                "message_he": f"דף הבית שלכם הוא דף זמני ('{ph}'), ועדיין לא אתר אמיתי."}
    return None


def build_context(snap: SiteSnapshot) -> Context:
    problem = site_problem(snap)
    pages = snap.pages if problem is None or problem["kind"] == "placeholder" else []
    rstate = robots_state(snap.robots)
    groups = parse_robots(snap.robots.text)[0] if rstate == "ok" else []
    page_urls = [p.url for p in pages[1:]]
    home_url = snap.home.url if snap.home else snap.requested_url
    access = []
    for bot, purpose in {**SEARCH_CRAWLERS, **TRAINING_CRAWLERS}.items():
        kind = "search" if bot in SEARCH_CRAWLERS else "training"
        note = ""
        if rstate == "ok":
            rules = robots_rules_for(groups, bot)
            allowed: bool | None = robots_allows(rules, home_url)
            blocked_pages = [u for u in page_urls if not robots_allows(rules, u)]
            if allowed and blocked_pages:
                note = f"blocked from {len(blocked_pages)} of the key pages we checked"
        elif rstate == "missing":
            allowed = True
        elif rstate == "server_error":
            allowed = False
            note = "robots.txt returns a server error"
        else:
            allowed = None
        access.append({"bot": bot, "purpose": purpose, "kind": kind, "allowed": allowed, "note": note})
    tel = list(dict.fromkeys(a["href"][4:].strip() for p in pages for a in p.soup.find_all("a", href=True)
                             if str(a["href"]).lower().startswith("tel:")))
    wa = list(dict.fromkeys(str(a["href"]) for p in pages for a in p.soup.find_all("a", href=True)
                            if WHATSAPP_RE.search(str(a["href"]).strip())))
    all_text = " ".join(p.text for p in pages)
    return Context(snap=snap, home=snap.home, pages=pages, problem=problem, all_text=all_text,
                   schema=collect_schema(pages), robots_state=rstate, robots_groups=groups,
                   crawler_access=access, tel_links=tel, whatsapp_links=wa, text_phones=find_phones(all_text))


def _cached(ctx: Context, key: str, make: Callable):
    if key not in ctx.cache:
        ctx.cache[key] = make()
    return ctx.cache[key]


def meta_content(page: Page, name: str = "description", prop: str = "") -> str:
    tag = (page.soup.find("meta", property=prop) if prop
           else page.soup.find("meta", attrs={"name": re.compile(f"^{name}$", re.I)}))
    return re.sub(r"\s+", " ", str(tag.get("content") or "")).strip() if tag else ""


def site_links(ctx: Context) -> list[str]:
    """Same-site page URLs linked from the scanned pages, plus the sitemap's pages."""
    def make():
        home_url = ctx.home.url if ctx.home else ctx.snap.requested_url
        out = []
        for p in ctx.pages:
            for a in p.soup.find_all("a", href=True):
                u = clean_link(p.url, a["href"])
                if u and same_site(u, home_url):
                    out.append(u)
        out += [u for u in ctx.snap.sitemap.page_urls if same_site(u, home_url)]
        return list(dict.fromkeys(out))
    return _cached(ctx, "site_links", make)


def ctx_catalog_sections(ctx: Context) -> dict[str, list[str]]:
    home_url = ctx.home.url if ctx.home else ctx.snap.requested_url
    return _cached(ctx, "catalog", lambda: catalog_sections(site_links(ctx), home_url))


def site_language(ctx: Context) -> str:
    """'he' when Hebrew is a big share of the homepage's letters (or the page says lang="he"), else 'en'."""
    def make():
        if ctx.home is None:
            return "en"
        sample = ctx.home.title + " " + " ".join(p.text for p in ctx.pages)[:30000]
        heb = len(HEB_LETTER_RE.findall(sample))
        lat = len(re.findall(r"[A-Za-z]", sample))
        html_tag = ctx.home.soup.find("html")
        lang_attr = str(html_tag.get("lang") or "").lower() if html_tag else ""
        if heb + lat < 20:
            return "he" if lang_attr.startswith(("he", "iw")) else "en"
        return "he" if heb >= 0.3 * (heb + lat) else "en"
    return _cached(ctx, "lang", make)


def prominent_text(ctx: Context) -> str:
    """Where a business says what it is: titles, h1s, descriptions, site name, schema names."""
    parts = []
    for p in ctx.pages:
        parts += [p.title, meta_content(p), meta_content(p, prop="og:site_name"),
                  meta_content(p, prop="og:description")]
        parts += [h.get_text(" ", strip=True) for h in p.soup.find_all("h1")]
    for it in ctx.schema.items:
        for k in ("name", "description", "alternateName"):
            if isinstance(it.get(k), str):
                parts.append(it[k])
    return "\n".join(x for x in parts if x)


def detect_profile(ctx: Context) -> tuple[str, str]:
    """(profile id, plain-language reason). Schema.org types count most, then business words in titles,
    headings and descriptions, then words in the body text and product signals (prices, shop features,
    catalog pages). Falls back to 'general' when nothing stands out."""
    scores = {pid: 0 for pid in _KEYWORDS}
    why: dict[str, list[str]] = {pid: [] for pid in _KEYWORDS}
    for pid, types in SCHEMA_PROFILES.items():
        hits = sorted(ctx.schema.types & types)
        if hits:
            strong = [x for x in hits if x not in WEAK_SCHEMA_TYPES]
            scores[pid] += 6 if strong else 2
            why[pid].append(f"schema type {(strong or hits)[0]}")
    prom, body = prominent_text(ctx), ctx.all_text
    for pid, kws in PROFILE_KEYWORDS.items():
        in_prom = [w for w, rx in kws if rx.search(prom)]
        in_body = [w for w, rx in kws if w not in in_prom and rx.search(body)]
        scores[pid] += 2 * min(len(in_prom), 4) + min(len(in_body), 3)
        words = in_prom + in_body
        if words:
            why[pid].append("the words " + _human_list([f"“{w}”" for w in words[:3]]) + " on the site")
    signals = []
    if any(ECOMMERCE_RE.search(p.html) for p in ctx.pages):
        scores["local_shop"] += 3
        signals.append("online-shop features")
    if PRODUCT_SCHEMA_TYPES & ctx.schema.types:
        scores["local_shop"] += 3
        signals.append("product data")
    prices = find_prices(ctx.all_text)
    if len(prices) >= 5 or has_price_range(ctx.all_text):
        scores["local_shop"] += 2
        signals.append(en_count(len(prices), "price") if len(prices) >= 2 else "a price range")
    if signals:
        why["local_shop"].append(_human_list(signals))
    if ctx_catalog_sections(ctx):
        for pid in ("local_shop", "b2b"):
            scores[pid] += 1
            why[pid].append("catalog pages")
    ranked = sorted(scores.items(), key=lambda kv: -kv[1])
    (best, s1), (second, s2) = ranked[0], ranked[1]
    if s1 < 3:
        return "general", "No clear signs of one business type, so we used the general profile."
    if s1 == s2:
        strong = [pid for pid in (best, second) if any(w.startswith("schema type") for w in why[pid])]
        if len(strong) != 1:
            return "general", (f"Signs of both {best} and {second}, so we used the general profile. "
                               "Choose one with --type.")
        best = strong[0]
    return best, f"Detected: {best}, from " + " and ".join(why[best][:2]) + "."


# ------------------------------------------------------------------------- checks

TITLES = {
    "crawlers": "AI and search tools are allowed to read your site",
    "training": "AI training crawlers",
    "crawler_view": "AI crawlers see the same site your visitors do",
    "content": "Your homepage text is readable by AI tools",
    "schema": "Your business details are labeled for machines",
    "phone": "Your phone number is easy to find",
    "address": "Your address and service area are clear",
    "hours": "Your opening hours are listed",
    "services": "Your services are spelled out",
    "prices": "Prices or price ranges are shown",
    "faq": "You answer common customer questions",
    "reviews": "Customer reviews are visible",
    "meta": "Your page title and summary describe the business",
    "headings": "Your homepage is organized with headings",
    "https": "Your site is secure (HTTPS)",
    "sitemap": "Search tools can find all your pages",
    "mobile": "Your site works on phones",
    "links": "Your menu links work",
    "llms": "llms.txt file",
    "phone_consistency": "Your phone and WhatsApp numbers match everywhere",
    "name_in_text": "Your business name is written in the text",
}
# Importance for the score. Each business-type profile (PROFILES) overrides some of these.
WEIGHTS = {
    "crawlers": 10, "crawler_view": 8, "content": 9, "schema": 8, "phone": 7, "address": 7, "hours": 7,
    "services": 6, "faq": 6, "phone_consistency": 6, "reviews": 5, "meta": 5, "name_in_text": 5, "prices": 4,
    "https": 4, "headings": 3, "sitemap": 3, "links": 3, "mobile": 2, "training": 0, "llms": 0,
}


TITLES_HE = {
    "crawlers": "כלי AI וחיפוש יכולים לקרוא את האתר",
    "training": "סורקים שאוספים מידע לאימון AI",
    "crawler_view": "סורקי AI רואים את אותו האתר שהלקוחות רואים",
    "content": "הטקסט בדף הבית קריא לכלי AI",
    "schema": "פרטי העסק מסומנים למכונות (schema.org)",
    "phone": "קל למצוא את מספר הטלפון",
    "address": "הכתובת ואזור השירות ברורים",
    "hours": "שעות הפתיחה מופיעות באתר",
    "services": "השירותים או המוצרים מפורטים",
    "prices": "מחירים או טווחי מחירים מוצגים",
    "faq": "יש תשובות לשאלות נפוצות",
    "reviews": "ביקורות של לקוחות מופיעות באתר",
    "meta": "כותרת הדף והתיאור מתארים את העסק",
    "headings": "דף הבית מאורגן בכותרות",
    "https": "האתר מאובטח (HTTPS)",
    "sitemap": "כלי חיפוש יכולים למצוא את כל העמודים",
    "mobile": "האתר מותאם לטלפון",
    "links": "הקישורים בתפריט עובדים",
    "llms": "קובץ llms.txt",
    "phone_consistency": "מספרי הטלפון והוואטסאפ זהים בכל האתר",
    "name_in_text": "שם העסק כתוב בטקסט של האתר",
}


def _bi(x) -> tuple[str, str]:
    """A check text: a plain English string, or an (English, Hebrew) pair."""
    return (x, "") if isinstance(x, str) else (x[0], x[1])


def _check(cid: str, status: str, found, why="", fix="", snippet: str = "") -> Check:
    """found / why / fix are (English, Hebrew) pairs; the Hebrew goes to check.he, like Fix.he."""
    (found, found_he), (why, why_he), (fix, fix_he) = _bi(found), _bi(why), _bi(fix)
    c = Check(cid, TITLES[cid], status, 0, found, why, fix, snippet)
    c.he = {"title": TITLES_HE[cid], "found": found_he, "why": why_he, "fix": fix_he}
    return c


def en_count(n: int, one: str, many: str = "") -> str:
    """'1 page' / '3 pages'."""
    return f"{n} {one if n == 1 else many or one + 's'}"


def he_count(n: int, one: str, many: str, masc: bool = False) -> str:
    """'עמוד אחד' / 'שאלה אחת' / '3 עמודים': in Hebrew 'one' follows the noun and agrees with it."""
    return f"{one} {'אחד' if masc else 'אחת'}" if n == 1 else f"{n} {many}"


def _human_list(items: list[str]) -> str:
    items = [i for i in items if i]
    return items[0] if len(items) == 1 else ", ".join(items[:-1]) + " and " + items[-1] if items else ""


def _b(word: str) -> str:
    """'in' as a Hebrew prefix: 'בדף הבית', 'ב-/contact'."""
    return ("ב" if HEB_LETTER_RE.match(word) else "ב-") + word


def _he_in(phrase: str) -> str:
    """'ב' + a Hebrew phrase; the definite article folds in: 'הטקסט' -> 'בטקסט', 'כותרות' -> 'בכותרות'."""
    return "ב" + (phrase[1:] if phrase.startswith("ה") else phrase)


def _he_list(items: list[str]) -> str:
    """'א, ב וג' ('ו-' before a word that isn't Hebrew: 'Googlebot ו-Bingbot')."""
    items = [i for i in items if i]
    if len(items) < 2:
        return items[0] if items else ""
    last = items[-1]
    return ", ".join(items[:-1]) + (" ו" if HEB_LETTER_RE.match(last) else " ו-") + last


# Hebrew for the template-made English phrases that end up inside check findings (network errors,
# page and sitemap problems, phone problems). Applied in order; anything technical (URLs, numbers,
# HTTP codes, bot names) passes through unchanged.
_HE_PHRASES = [
    (r"^(\S+) didn't work \((.*)\), so we checked (\S+) instead\.$", r"\1 לא עבד (\2), ולכן בדקנו את \3 במקום."),
    (r"^(\S+) redirects to (\S+), so we checked that site\.$", r"\1 מפנה אל \2, ולכן בדקנו את האתר הזה."),
    (r"^Our normal visit was turned away, but a visit as (\S+) worked, so we checked that version\.$",
     r"הביקור הרגיל שלנו נחסם, אבל ביקור בתור \1 הצליח, ולכן בדקנו את הגרסה הזו."),
    (r"^AI crawlers get a fuller version of your site than browsers do, so we checked the pages as (\S+) sees "
     r"them\.$", r"סורקי AI מקבלים גרסה מלאה יותר של האתר מאשר דפדפנים, ולכן בדקנו את העמודים כפי ש-\1 רואה אותם."),
    (r"the site's security certificate \(SSL\) didn't work", "תעודת האבטחה (SSL) של האתר לא עבדה"),
    (r"the site didn't answer within (\d+) seconds", r"האתר לא ענה תוך \1 שניות"),
    (r"the address redirects in a loop", "הכתובת מפנה בלולאה"),
    (r"we couldn't connect \(the address may not exist or the server is down\)",
     "לא הצלחנו להתחבר (ייתכן שהכתובת לא קיימת או שהשרת לא פעיל)"),
    (r"the link address is malformed", "כתובת הקישור שגויה"),
    (r"the site refused the visit with HTTP (\d+)( \([^)]*\))?\. A firewall or bot protection is probably "
     r"turning away automated visitors", r"האתר דחה את הביקור (HTTP \1)\2. כנראה חומת אש או הגנה מפני בוטים "
     r"חוסמת ביקורים אוטומטיים"),
    (r"the page wasn't found \(HTTP 404\)", "העמוד לא נמצא (HTTP 404)"),
    (r"the server returned an error \(HTTP (\d+)\)", r"השרת החזיר שגיאה (HTTP \1)"),
    (r"the site returned HTTP (\d+)", r"האתר החזיר HTTP \1"),
    (r"Your homepage: ", "דף הבית: "),
    (r"We couldn't load (\S+): ", r"לא הצלחנו לטעון את \1: "),
    (r"(\S+) isn't a web page \(([^)]*)\)", r"\1 אינו דף אינטרנט (\2)"),
    (r"not a web page \(([^)]*)\)", r"אינו דף אינטרנט (\1)"),
    (r"We couldn't load the homepage\.", "לא הצלחנו לטעון את דף הבית."),
    (r"doesn't load: ", "לא נטען: "),
    (r"couldn't load: ", "לא נטען: "),
    (r"returns HTTP (\d+) \(page not found\)", r"מחזיר HTTP \1 (העמוד לא נמצא)"),
    (r"returns HTTP (\d+)", r"מחזיר HTTP \1"),
    (r"server error \(HTTP (\d+)\)", r"שגיאת שרת (HTTP \1)"),
    (r"redirects to another site \(([^)]*)\), so we didn't count it as yours",
     r"מפנה לאתר אחר (\1), ולכן לא ספרנו אותו כחלק מהאתר שלכם"),
    (r"showed a bot-check page instead of content", "הציג דף בדיקת בוטים במקום תוכן"),
    (r"isn't an XML sitemap", "אינו מפת אתר בפורמט XML"),
    (r"lists no pages", "לא מופיעים בו עמודים"),
    (r"lists pages on another domain \(([^)]*)\)", r"מופיעים בו עמודים מדומיין אחר (\1)"),
    (r"has an extra 0 after the country code \((\d+)\)\. After 972 the leading 0 is dropped: it should be (\d+)",
     r"יש בו 0 מיותר אחרי קידומת המדינה (\1). אחרי 972 מורידים את ה-0, כלומר צריך להיות \2"),
    (r"isn't a valid Israeli number \((\d+) has the wrong number of digits\)",
     r"אינו מספר ישראלי תקין (ב-\1 יש מספר ספרות שגוי)"),
    (r"doesn't look like a valid phone number \((\d+)\)", r"לא נראה כמו מספר טלפון תקין (\1)"),
    (r"is missing the country code \((\d+)\)\. WhatsApp links need the international form: (\d+)",
     r"חסרה בו קידומת המדינה (\1). קישורי וואטסאפ צריכים את הצורה הבינלאומית: \2"),
    (r"no answer", "אין תשובה"),
]
_HE_PHRASE_RES = [(re.compile(p), r) for p, r in _HE_PHRASES]


def he_phrase(text: str) -> str:
    """Hebrew for an English problem/error phrase built from the templates above."""
    for rx, repl in _HE_PHRASE_RES:
        text = rx.sub(repl, text)
    return text


def check_crawlers(ctx: Context) -> Check:
    why = ("Blocked tools can't read your pages, so they can't recommend or link to you.",
           "כלי שנחסם לא יכול לקרוא את העמודים שלכם, ולכן הוא לא ימליץ עליכם ולא יקשר אליכם.")
    if ctx.home is not None and (ctx.problem is None or ctx.problem["kind"] == "placeholder"):
        noindex = find_noindex(ctx.home)
        if noindex:
            return _check("crawlers", "fail",
                          (f"Your homepage tells search engines not to list it ({noindex}).",
                           f"דף הבית שלכם מבקש ממנועי חיפוש לא להציג אותו ({noindex})."),
                          ("If search engines can't list your site, AI assistants that rely on them won't find you either.",
                           "אם מנועי חיפוש לא מציגים את האתר, גם עוזרי AI שנשענים עליהם לא ימצאו אתכם."),
                          ("Remove the 'noindex' setting. In most website builders it's an option like "
                           "'Hide this page from search engines'.",
                           "בטלו את ההגדרה noindex. ברוב מערכות האתרים זו אפשרות בשם דומה ל'הסתר את העמוד ממנועי חיפוש'."))
    if ctx.robots_state == "server_error":
        st = ctx.snap.robots.status
        return _check("crawlers", "fail",
                      (f"Your robots.txt file returns a server error (HTTP {st}). Crawlers "
                       "treat that as 'keep out of the whole site' until it works again.",
                       f"קובץ robots.txt שלכם מחזיר שגיאת שרת (HTTP {st}). סורקים מבינים את זה כ'אסור להיכנס לכל "
                       "האתר' עד שהקובץ יעבוד שוב."), why,
                      ("Ask whoever hosts your site to fix robots.txt so it loads (or returns 'not found').",
                       "בקשו ממי שמאחסן את האתר לתקן את robots.txt כך שייטען (או יחזיר 'לא נמצא')."))
    if ctx.robots_state == "unknown":
        err = ctx.snap.robots.error if ctx.snap.robots else ""
        return _check("crawlers", "unknown",
                      (f"We couldn't load your robots.txt file ({err or 'no answer'}), so we can't tell which "
                       "crawlers it allows. Crawlers that can't load it usually stay away.",
                       f"לא הצלחנו לטעון את קובץ robots.txt שלכם ({he_phrase(err or 'no answer')}), ולכן אנחנו לא "
                       "יודעים אילו סורקים הוא מתיר. סורקים שלא מצליחים לטעון אותו בדרך כלל לא נכנסים."), why,
                      ("Check that yoursite/robots.txt opens in a browser.",
                       "בדקו שהכתובת yoursite/robots.txt נפתחת בדפדפן."))
    search = [c for c in ctx.crawler_access if c["kind"] == "search"]
    blocked = [c["bot"] for c in search if c["allowed"] is False]
    partly = [c["bot"] for c in search if c["allowed"] and c["note"]]
    hidden = [p.url for p in ctx.pages[1:] if find_noindex(p)]
    if blocked:
        bad = "Googlebot" in blocked or len(blocked) >= 3
        return _check("crawlers", "fail" if bad else "warn",
                      (f"Your robots.txt file blocks: {', '.join(blocked)}.",
                       f"קובץ robots.txt שלכם חוסם את: {', '.join(blocked)}."), why,
                      ("Edit robots.txt so these crawlers are allowed. Ask whoever manages your site; "
                       "it's usually a one-line change per crawler.",
                       "עדכנו את robots.txt כך שהסורקים האלה יורשו. בקשו ממי שמנהל את האתר; בדרך כלל זה שינוי של "
                       "שורה אחת לכל סורק."))
    if partly or hidden:
        bits, bits_he = [], []
        if partly:
            bits.append(f"robots.txt blocks {', '.join(partly)} from some of your key pages")
            bits_he.append(f"קובץ robots.txt חוסם את {', '.join(partly)} מחלק מהעמודים החשובים")
        if hidden:
            one = len(hidden) == 1
            bits.append(f"{en_count(len(hidden), 'key page')} {'is' if one else 'are'} marked 'noindex' "
                        f"({', '.join(hidden[:3])})")
            bits_he.append(("עמוד חשוב אחד מסומן" if one else f"{len(hidden)} עמודים חשובים מסומנים")
                           + f" noindex ({', '.join(hidden[:3])})")
        return _check("crawlers", "warn", (_human_list(bits).capitalize() + ".", _he_list(bits_he) + "."), why,
                      ("Allow AI and search crawlers to read your contact, services and FAQ pages.",
                       "אפשרו לסורקי AI וחיפוש לקרוא את עמודי יצירת הקשר, השירותים והשאלות הנפוצות."))
    status = ctx.snap.robots.status if ctx.snap.robots else None
    if ctx.robots_state == "ok":
        found = ("robots.txt allows the main AI search crawlers.",
                 "קובץ robots.txt מתיר את סורקי החיפוש העיקריים של כלי ה-AI.")
    elif status in (401, 403):
        found = (f"Your robots.txt file is blocked too (HTTP {status}). Crawlers treat that as 'no restrictions', "
                 "so robots.txt itself isn't stopping them.",
                 f"גם קובץ robots.txt חסום (HTTP {status}). סורקים מבינים את זה כ'אין הגבלות', כך שהקובץ עצמו "
                 "לא עוצר אותם.")
    else:
        found = ("There's no robots.txt file, so crawlers are allowed everywhere.",
                 "אין קובץ robots.txt, ולכן סורקים יכולים להיכנס לכל מקום באתר.")
    return _check("crawlers", "pass", found)


def check_training(ctx: Context) -> Check:
    blocked = [c["bot"] for c in ctx.crawler_access if c["kind"] == "training" and c["allowed"] is False]
    unknown = all(c["allowed"] is None for c in ctx.crawler_access)
    found = (("We couldn't read robots.txt.", "לא הצלחנו לקרוא את robots.txt.") if unknown else
             (f"Blocked: {', '.join(blocked)}.", f"חסומים: {', '.join(blocked)}.") if blocked else
             ("All AI training crawlers are allowed.", "כל סורקי האימון של כלי ה-AI מורשים."))
    return _check("training", "info", found,
                  fix=("This is a business choice. Blocking training crawlers doesn't stop AI search tools from citing you.",
                       "זו החלטה עסקית. חסימת סורקי אימון לא מונעת מכלי חיפוש של AI לצטט אתכם."))


PURPOSE_HE = {"ChatGPT search": "החיפוש של ChatGPT", "Anthropic's crawler for Claude": "הסורק של Anthropic עבור Claude"}


def _purpose_he(v: CrawlerView) -> str:
    return PURPOSE_HE.get(v.purpose, v.purpose)


def _block_reason(p: Page) -> tuple[str, str, str, str] | None:
    """(who blocks, what the crawler got, the same two in Hebrew) for an error or bot-check page."""
    challenge = detect_challenge(p)
    if p.status < 400 and not challenge:
        return None
    named = f", {challenge}" if challenge and challenge != "bot check" else ""
    what = f"a bot-check / block page ('{p.title or 'untitled'}'{named})" if challenge else f"HTTP {p.status}"
    what_he = f"דף בדיקת בוטים או חסימה ('{p.title or 'ללא שם'}'{named})" if challenge else f"HTTP {p.status}"
    vendor = firewall_vendor(p.headers)
    v = f" ({vendor})" if vendor and not challenge else ""
    return "your firewall or bot protection" + v, what, "חומת האש או ההגנה מפני בוטים שלכם" + v, what_he


def _blocked_summary(items: list[tuple[CrawlerView, str, str]]) -> tuple[str, str]:
    """One sentence per distinct block reason, naming every crawler that got it (English, Hebrew)."""
    groups: dict[tuple, list[CrawlerView]] = {}
    out, out_he = [], []
    for v, sentence, sentence_he in items:
        reason = _block_reason(v.page) if v.page else None
        if reason:
            groups.setdefault(reason, []).append(v)
        else:                       # e.g. a placeholder served only to crawlers
            out.append(sentence)
            out_he.append(sentence_he)
    for (by, what, by_he, what_he), vs in groups.items():
        bots = [v.bot for v in vs]
        out.insert(0, f"It looks like {by} blocks {_human_list([v.purpose for v in vs])}: visiting as "
                      f"{_human_list(bots)} got {what}.")
        out_he.insert(0, f"נראה ש{by_he} חוסמת את {_he_list([_purpose_he(v) for v in vs])}: ביקור בתור "
                         f"{_he_list(bots)} קיבל {what_he}.")
    return " ".join(out), " ".join(out_he)


def describe_view(view: CrawlerView, normal: Page | None) -> tuple[str, str]:
    """(verdict, plain-language sentence) comparing one crawler view with the normal visit.
    Verdicts: same, richer, poorer, different, blocked, placeholder, error."""
    verdict, en, _he = describe_view_bi(view, normal)
    return verdict, en


def describe_view_bi(view: CrawlerView, normal: Page | None) -> tuple[str, str, str]:
    """(verdict, English sentence, Hebrew sentence); see describe_view."""
    who, who_he = f"{view.purpose} ({view.bot})", f"{_purpose_he(view)} ({view.bot})"
    p = view.page
    if p is None:
        err = view.error or "no answer"
        return "error", f"Visiting as {view.bot} failed: {err}.", f"הביקור בתור {view.bot} נכשל: {he_phrase(err)}."
    block = _block_reason(p)
    if block:
        by, what, by_he, what_he = block
        return ("blocked", f"It looks like {by} blocks {who}: visiting as {view.bot} got {what}.",
                f"נראה ש{by_he} חוסמת את {who_he}: ביקור בתור {view.bot} קיבל {what_he}.")
    if normal is None or not _usable(normal):
        return ("same", f"{who} gets your real homepage ({p.words} words).",
                f"{who_he} מקבל את דף הבית האמיתי שלכם ({p.words} מילים).")
    ph, nph = detect_placeholder(p), detect_placeholder(normal)
    if ph and not nph:
        return ("placeholder", f"{who} gets a placeholder page ('{ph}') instead of your homepage.",
                f"{who_he} מקבל דף זמני ('{ph}') במקום דף הבית שלכם.")
    if is_richer(p, normal):
        if '"isInSEO":true' in p.html and p.words <= normal.words * 1.2 + 30:
            return ("richer", *(f"{who} gets a server-rendered version of your site (the one your website builder "
                              "makes for search engines), with content that browsers only get through JavaScript. "
                              "That's fine; we checked that version.",
                              f"{who_he} מקבל גרסה של האתר שנבנית בשרת (זו שמערכת האתר מכינה למנועי חיפוש), עם "
                              "תוכן שדפדפנים מקבלים רק דרך JavaScript. זה בסדר, ואת הגרסה הזו בדקנו."))
        return ("richer", *(f"{who} gets a fuller version of your homepage ({p.words} words vs {normal.words} "
                          "for browsers). That's fine; we checked that version.",
                          f"{who_he} מקבל גרסה מלאה יותר של דף הבית ({p.words} מילים, לעומת {normal.words} "
                          "בדפדפן). זה בסדר, ואת הגרסה הזו בדקנו."))
    if p.words < normal.words * 0.6 and normal.words - p.words > 50:
        return ("poorer", *(f"{who} gets a much shorter version of your homepage ({p.words} words vs "
                          f"{normal.words} for browsers).",
                          f"{who_he} מקבל גרסה קצרה בהרבה של דף הבית ({p.words} מילים, לעומת {normal.words} בדפדפן)."))
    if p.title and normal.title and p.title.strip().lower() != normal.title.strip().lower():
        return ("different", *(f"{who} gets a different version of the page (title '{p.title}' instead of "
                             f"'{normal.title}').",
                             f"{who_he} מקבל גרסה אחרת של העמוד (הכותרת '{p.title}' במקום '{normal.title}')."))
    return ("same", f"{who} sees the same homepage your visitors do.",
            f"{who_he} רואה את אותו דף בית שהמבקרים שלכם רואים.")


def check_crawler_view(ctx: Context) -> Check:
    views = ctx.snap.crawler_views
    if not views:
        return _check("crawler_view", "unknown", ("We couldn't load the homepage, so we couldn't compare what "
                      "AI crawlers get.", "לא הצלחנו לטעון את דף הבית, ולכן לא יכולנו להשוות מה סורקי AI מקבלים."))
    normal = ctx.snap.normal_home
    verdicts = [(v, *describe_view_bi(v, normal)) for v in views]
    blocked = [(v, s, h) for v, verdict, s, h in verdicts if verdict in ("blocked", "placeholder")]
    worse = [(v, s, h) for v, verdict, s, h in verdicts if verdict in ("poorer", "different")]
    richer = [(v, s, h) for v, verdict, s, h in verdicts if verdict == "richer"]
    errors = [v for v, verdict, _, _ in verdicts if verdict == "error"]
    why = ("AI assistants only know what their crawlers can read. If a firewall turns their crawler away, "
           "or serves it a different page, they can't describe or recommend you correctly.",
           "עוזרי AI יודעים רק מה שהסורקים שלהם מצליחים לקרוא. אם חומת אש חוסמת את הסורק, או מגישה לו עמוד אחר, "
           "הם לא יוכלו לתאר אתכם או להמליץ עליכם נכון.")
    search_blocked = [(v, s) for v, s, _ in blocked if v.bot not in TRAINING_CRAWLERS]
    if blocked and not search_blocked:
        ok = [v for v, verdict, _, _ in verdicts if verdict not in ("blocked", "placeholder", "error")]
        summary, summary_he = _blocked_summary(blocked)
        names = [v.purpose for v in ok]
        return _check("crawler_view", "pass",
                      ((f"{_human_list(names)} get{'s' if len(ok) == 1 else ''} your real homepage. " if ok else "")
                       + summary
                       + " ClaudeBot mainly collects training data, so this looks like a 'block AI training bots' "
                         "setting. That's a business choice and doesn't stop AI search tools from citing you; just "
                         "make sure Claude-SearchBot and Claude-User aren't blocked too.",
                       (f"{_he_list([_purpose_he(v) for v in ok])} מקבלים את דף הבית האמיתי שלכם. " if ok else "")
                       + summary_he
                       + " ClaudeBot אוסף בעיקר מידע לאימון, אז זה נראה כמו הגדרה של 'חסימת בוטים לאימון AI'. זו "
                         "החלטה עסקית, והיא לא מונעת מכלי חיפוש של AI לצטט אתכם. רק ודאו ש-Claude-SearchBot "
                         "ו-Claude-User לא חסומים גם הם."))
    if blocked:
        names = _human_list([v.purpose for v, _ in search_blocked])
        names_he = _he_list([_purpose_he(v) for v, _ in search_blocked])
        allowed_by_robots = all(c["allowed"] for c in ctx.crawler_access
                                if c["bot"] in {v.bot for v, _, _ in blocked} and c["allowed"] is not None)
        by_robots = allowed_by_robots and ctx.robots_state in ("ok", "missing")
        summary, summary_he = _blocked_summary(blocked)
        return _check("crawler_view", "fail",
                      (summary
                       + (" robots.txt allows them, so this comes from your firewall or hosting, not robots.txt."
                          if by_robots else "")
                       + " (We visit honestly as 'GEO-Audit-POC simulating <crawler>'; a firewall that checks "
                         "crawler IP addresses may treat the real crawler differently.)",
                       summary_he
                       + (" קובץ robots.txt מתיר אותם, כך שהחסימה מגיעה מחומת האש או מהאחסון, לא מ-robots.txt."
                          if by_robots else "")
                       + " (אנחנו מבקרים בגלוי בשם 'GEO-Audit-POC simulating <crawler>'. חומת אש שבודקת את כתובות "
                         "ה-IP של הסורקים עשויה להתייחס לסורק האמיתי אחרת.)"),
                      why,
                      (f"Your firewall probably blocks {names}. In your firewall or bot-protection settings "
                       "(Cloudflare, Wordfence, Anubis, your host's 'bot protection'), allow verified AI search "
                       "crawlers such as OAI-SearchBot, Claude-SearchBot and PerplexityBot.",
                       f"כנראה שחומת האש שלכם חוסמת את {names_he}. בהגדרות חומת האש או ההגנה מפני בוטים (Cloudflare, "
                       "Wordfence, Anubis או 'הגנה מבוטים' אצל חברת האחסון), אפשרו סורקי חיפוש מאומתים של AI, כמו "
                       "OAI-SearchBot, Claude-SearchBot ו-PerplexityBot."))
    if worse:
        return _check("crawler_view", "warn", (" ".join(s for _, s, _ in worse), " ".join(h for _, _, h in worse)),
                      why, ("AI crawlers get a different version of the page. Ask your developer or website builder "
                            "to serve crawlers the same content as visitors.",
                            "סורקי AI מקבלים גרסה אחרת של העמוד. בקשו מהמפתח או ממערכת האתר להגיש לסורקים את אותו "
                            "תוכן שמקבלים המבקרים."))
    if errors and len(errors) == len(views):
        return _check("crawler_view", "unknown",
                      ("Our visits as AI crawlers failed: " + "; ".join(f"{v.bot}: {v.error}" for v in errors) + ".",
                       "הביקורים שלנו בתור סורקי AI נכשלו: "
                       + "; ".join(f"{v.bot}: {he_phrase(v.error)}" for v in errors) + "."))
    if richer:
        return _check("crawler_view", "pass", (richer[0][1], richer[0][2]))
    return _check("crawler_view", "pass", ("The ChatGPT search, Claude and Perplexity crawlers get the same homepage "
                  "your visitors do.", "הסורקים של ChatGPT, Claude ו-Perplexity מקבלים את אותו דף בית שהמבקרים "
                  "שלכם רואים."))


def check_content(ctx: Context) -> Check:
    home = ctx.home
    kind = ctx.problem["kind"] if ctx.problem else ""
    if kind == "unreachable":
        return _check("content", "unknown", (f"Not checked: {ctx.problem['message']}",
                                             f"לא נבדק: {ctx.problem['message_he']}"))
    if kind in ("blocked", "challenge"):
        # We only get here when no simulated AI crawler got a real page either.
        return _check("content", "fail",
                      ("AI crawlers can't read any text on your homepage: they get "
                       + ("a bot-check page." if kind == "challenge" else f"an error page (HTTP {home.status}).")
                       + " Our normal visit got the same.",
                       "סורקי AI לא יכולים לקרוא שום טקסט בדף הבית שלכם: הם מקבלים "
                       + ("דף בדיקת בוטים." if kind == "challenge" else f"דף שגיאה (HTTP {home.status}).")
                       + " גם הביקור הרגיל שלנו קיבל את אותו הדבר."),
                      ("If AI tools can't read your pages, they can't describe or recommend your business.",
                       "אם כלי AI לא יכולים לקרוא את העמודים שלכם, הם לא יכולים לתאר את העסק או להמליץ עליו."),
                      ("Let AI search crawlers through your firewall or bot protection (see 'AI crawlers see the same "
                       "site your visitors do' in this report).",
                       "אפשרו לסורקי החיפוש של AI לעבור את חומת האש או ההגנה מפני בוטים (ראו בדוח את הבדיקה "
                       "'סורקי AI רואים את אותו האתר שהלקוחות רואים')."))
    if kind == "placeholder":
        return _check("content", "fail", (ctx.problem["message"], ctx.problem["message_he"]),
                      ("AI tools can only describe what's on your site. A placeholder page tells them nothing.",
                       "כלי AI יכולים לתאר רק את מה שכתוב באתר. דף זמני לא מספר להם כלום."),
                      ("Publish your real website (even one page saying what you do, where, and how to reach you).",
                       "פרסמו את האתר האמיתי (אפילו עמוד אחד שאומר מה אתם עושים, איפה, ואיך יוצרים קשר)."))
    words = home.words
    scripts = len(home.soup.find_all("script"))
    if words >= 150:
        return _check("content", "pass", (f"{words} words of readable text on the homepage.",
                                          f"בדף הבית יש {words} מילים של טקסט קריא."))
    return _check("content", "warn" if words >= 60 else "fail",
                  (f"Only {words} words of readable text on the homepage ({scripts} scripts on the page).",
                   f"בדף הבית יש רק {words} מילים של טקסט קריא ({scripts} סקריפטים בעמוד)."),
                  ("Many AI crawlers don't run JavaScript. If your text only appears after scripts run, "
                   "or there's very little of it, AI tools have almost nothing to work with.",
                   "הרבה סורקי AI לא מריצים JavaScript. אם הטקסט מופיע רק אחרי שסקריפטים רצים, או שיש מעט ממנו, "
                   "לכלי AI כמעט אין עם מה לעבוד."),
                  ("Add a few clear paragraphs to the homepage: what you do, who you serve, and where you are. "
                   "If your site builder loads text with JavaScript, ask your developer about server-side rendering.",
                   "הוסיפו לדף הבית כמה פסקאות ברורות: מה אתם עושים, למי, ואיפה. אם מערכת האתר טוענת את הטקסט "
                   "עם JavaScript, שאלו את המפתח על הצגה מהשרת (server-side rendering)."))


def _has_address_value(v) -> bool:
    if isinstance(v, list):
        return any(_has_address_value(x) for x in v)
    if isinstance(v, dict):
        return any(str(x).strip() for k, x in v.items() if not k.startswith("@") and x)
    return bool(str(v or "").strip())


ORG_TYPES = {"Organization", "Corporation", "NGO", "OnlineBusiness", "OnlineStore", "Manufacturer"}


def merge_items(items: list[dict]) -> dict:
    merged: dict = {}
    for it in items:
        for k, v in it.items():
            if v not in (None, "", [], {}) and k not in merged:
                merged[k] = v
    return merged


def business_items(ctx: Context) -> tuple[list[dict], dict]:
    """The schema.org items that describe the business, and their fields merged. For profiles where
    Organization is the right type (B2B), Organization data counts too."""
    sd = ctx.schema
    if sd.biz_items:
        return sd.biz_items, sd.merged
    if ctx.profile.organization_schema_ok:
        orgs = [it for it in sd.items if set(schema_types(it)) & ORG_TYPES]
        return orgs, merge_items(orgs)
    return [], {}


def check_schema(ctx: Context) -> Check:
    sd = ctx.schema
    needed = {"name": "name", "address": "address", "telephone": "phone",
              "openingHours|openingHoursSpecification": "opening hours"}
    if "hours" in ctx.profile.less:
        needed.pop("openingHours|openingHoursSpecification")
    # No business JSON-LD from a placeholder page: it would describe the domain, not the business.
    snippet = "" if ctx.problem and ctx.problem["kind"] == "placeholder" else build_schema_snippet(ctx)
    invalid_note = f" {sd.invalid} block(s) of structured data have errors." if sd.invalid else ""
    invalid_he = f" ב-{sd.invalid} מקטעים של נתונים מובנים יש שגיאות." if sd.invalid else ""
    why = ("Labeled data lets AI tools read your name, address, phone and hours without guessing.",
           "נתונים מסומנים מאפשרים לכלי AI לקרוא את השם, הכתובת, הטלפון והשעות שלכם בלי לנחש.")
    field_he = {"name": "שם", "address": "כתובת", "phone": "טלפון", "opening hours": "שעות פתיחה"}
    items, merged = business_items(ctx)
    if items:
        missing = [label for keys, label in needed.items()
                   if not any(_has_address_value(merged.get(k)) for k in keys.split("|"))]
        types_found = sorted({t for it in items for t in schema_types(it)})
        return _check("schema", "warn" if (missing or sd.invalid) else "pass",
                      (f"Found {', '.join(types_found)} data." + (f" Missing: {', '.join(missing)}." if missing else "")
                       + invalid_note,
                       f"נמצאו נתונים מסוג {', '.join(types_found)}."
                       + (f" חסר: {', '.join(field_he[m] for m in missing)}." if missing else "") + invalid_he),
                      why,
                      (("Fill in the missing fields in your business data. A starter snippet is included in the "
                        "HTML report.", "השלימו את השדות החסרים בנתוני העסק. יש קוד מוכן להתחלה בדוח.") if missing
                       else ("Fix the errors in your structured data. Google's Rich Results Test shows what's wrong.",
                             "תקנו את השגיאות בנתונים המובנים. הכלי Rich Results Test של גוגל מראה מה לא תקין.")),
                      snippet if missing else "")
    generic = bool({"Organization", "Corporation", "OnlineBusiness", "OnlineStore"} & sd.types)
    wanted = "Organization" if ctx.profile.organization_schema_ok else "LocalBusiness"
    return _check("schema", "warn" if generic else "fail",
                  (("Only generic 'Organization' data found, not local business data." if generic
                    else f"No business data found (schema.org {wanted}).") + invalid_note,
                   ("נמצאו רק נתונים כלליים מסוג Organization, בלי נתונים של עסק מקומי." if generic
                    else f"לא נמצאו נתוני עסק (schema.org {wanted}).") + invalid_he), why,
                  ("Add business data to your homepage (a starter snippet is in the HTML report). "
                   "WordPress SEO plugins, Wix and Squarespace also have settings for business info.",
                   "הוסיפו נתוני עסק לדף הבית (יש קוד מוכן להתחלה בדוח). לתוספי SEO של וורדפרס, ל-Wix ול-Squarespace "
                   "יש גם הגדרות לפרטי העסק."), snippet)


def check_phone(ctx: Context) -> Check:
    schema_tel = ctx.schema.merged.get("telephone")
    if ctx.tel_links:
        return _check("phone", "pass", (f"Phone number found as a tap-to-call link ({ctx.tel_links[0]}).",
                                        f"נמצא מספר טלפון כקישור חיוג ({ctx.tel_links[0]})."))
    if ctx.whatsapp_links:
        extra = f" and in the text ({ctx.text_phones[0]})" if ctx.text_phones else ""
        extra_he = f" וגם מספר בטקסט ({ctx.text_phones[0]})" if ctx.text_phones else ""
        return _check("phone", "pass", (f"WhatsApp link found{extra}.", f"נמצא קישור לוואטסאפ{extra_he}."))
    if ctx.text_phones:
        return _check("phone", "pass", (f"Phone number found in the text ({ctx.text_phones[0]}).",
                                        f"נמצא מספר טלפון בטקסט ({ctx.text_phones[0]})."))
    if schema_tel:
        return _check("phone", "warn", (f"Phone number found only in hidden business data ({schema_tel}).",
                                        f"מספר הטלפון נמצא רק בנתוני העסק המוסתרים ({schema_tel})."),
                      ("People and AI tools look for a visible number.", "אנשים וכלי AI מחפשים מספר שרואים בעמוד."),
                      ("Show your phone number on the page too, as a tap-to-call link.",
                       "הציגו את מספר הטלפון גם בעמוד עצמו, כקישור חיוג."))
    return _check("phone", "fail", ("No phone number found on the pages we scanned.",
                                    "לא מצאנו מספר טלפון בעמודים שבדקנו."),
                  ("AI assistants often answer 'how do I contact them?' People also trust businesses they can call.",
                   "עוזרי AI עונים הרבה על השאלה 'איך יוצרים איתם קשר?'. וגם אנשים סומכים יותר על עסק שאפשר להתקשר אליו."),
                  ("Put your phone number in the header or footer of every page, as a tap-to-call link.",
                   "שימו את מספר הטלפון בראש או בתחתית של כל עמוד, כקישור חיוג."))


@dataclass
class PhoneHit:
    key: str              # normalised number, e.g. '0524346148'
    display: str          # '052-434-6148'
    channel: str          # call | whatsapp | text | description | schema
    page: str             # the page URL ('' for schema data)
    raw: str
    problem: str = ""     # why the number is malformed, if it is


CHANNEL_WORDS = {"call": "tap-to-call link", "whatsapp": "WhatsApp button", "text": "page text",
                 "description": "page description (meta description)", "schema": "business data (schema.org)"}
BRANCH_RE = re.compile(r"\b(?:branch(?:es)?|locations|our (?:stores|shops|clinics|offices))\b"
                       r"|סניף|סניפים|הסניפים|סניפי|הסניף", re.I)


def collect_phone_hits(ctx: Context) -> list[PhoneHit]:
    """Every phone number on the scanned pages: tel: links, WhatsApp links, visible text (not fax),
    meta descriptions and schema.org telephone values."""
    def make():
        hits = []
        for p in ctx.pages:
            for a in p.soup.find_all("a", href=True):
                href = str(a["href"]).strip()
                if href.lower().startswith("tel:"):
                    key, disp, prob = normalize_phone(href)
                    if key:
                        hits.append(PhoneHit(key, disp, "call", p.url, href[4:].strip(), prob))
                elif WHATSAPP_RE.search(href) and whatsapp_number(href):
                    num = whatsapp_number(href)
                    key, disp, prob = normalize_phone(num, whatsapp=True)
                    hits.append(PhoneHit(key, disp, "whatsapp", p.url, num, prob))
            for channel, text in (("text", p.text), ("description", meta_content(p))):
                for raw, start in find_phone_spans(text):
                    if FAX_BEFORE_RE.search(text[max(0, start - 20):start]):
                        continue
                    key, disp, prob = normalize_phone(raw)
                    if key and not prob:
                        hits.append(PhoneHit(key, disp, channel, p.url, raw))
        for it in ctx.schema.items:
            tels = it.get("telephone")
            for raw in (tels if isinstance(tels, list) else [tels]):
                if isinstance(raw, str) and raw.strip():
                    key, disp, prob = normalize_phone(raw)
                    if key:
                        hits.append(PhoneHit(key, disp, "schema", "", raw, prob))
        return hits
    return _cached(ctx, "phone_hits", make)


CHANNEL_WORDS_HE = {"call": "קישור חיוג", "whatsapp": "כפתור וואטסאפ", "text": "טקסט העמוד",
                    "description": "תיאור העמוד (meta description)", "schema": "נתוני העסק (schema.org)"}


def page_label(ctx: Context, url: str, lang: str = "en") -> str:
    if not url:
        return "נתוני העסק" if lang == "he" else "your business data"
    if ctx.home is not None and url_key(url) == url_key(ctx.home.url):
        return "דף הבית" if lang == "he" else "the homepage"
    return unquote(urlsplit(url).path) or url


def phone_where(ctx: Context, hits: list[PhoneHit], lang: str = "en") -> str:
    """'052-434-6148: WhatsApp button on the homepage; page text on /contact and /faq. 050-...: ...'"""
    words = CHANNEL_WORDS_HE if lang == "he" else CHANNEL_WORDS
    by_key: dict[str, dict[str, list[str]]] = {}
    display = {}
    for h in hits:
        display.setdefault(h.key, h.display)
        pages = by_key.setdefault(h.key, {}).setdefault(h.channel, [])
        label = page_label(ctx, h.page, lang)
        if label not in pages:
            pages.append(label)
    out = []
    for key, chans in by_key.items():
        parts = []
        for ch, pages in chans.items():
            if ch == "schema":
                parts.append(words[ch])
            elif lang == "he":
                shown = pages[:3] + ([f"עוד {len(pages) - 3}"] if len(pages) > 3 else [])
                parts.append(f"{words[ch]} ({', '.join(shown)})")
            else:
                shown = pages[:3] + ([f"{len(pages) - 3} more"] if len(pages) > 3 else [])
                parts.append(f"{words[ch]} on {_human_list(shown)}")
        out.append(f"{display[key]}: " + "; ".join(parts) + ".")
    return " ".join(out)


def _disjoint_pages(hits: list[PhoneHit], channels: set) -> tuple | None:
    """Two pages whose numbers in these channels don't overlap at all: (page a, keys a, page b, keys b)."""
    sets: dict[str, set] = {}
    for h in hits:
        if h.channel in channels and h.page:
            sets.setdefault(h.page, set()).add(h.key)
    items = list(sets.items())
    for i, (pa, ka) in enumerate(items):
        for pb, kb in items[i + 1:]:
            if not ka & kb:
                return pa, ka, pb, kb
    return None


def _nearest_city(window: str) -> str:
    """The last known town in the text before a phone number. 'שדרות' followed by a name is a
    boulevard ('שדרות הנשיא'), not the town of Sderot."""
    found = [m.group(1) for m in _CITY_RE.finditer(window)
             if not (m.group(1) == "שדרות" and re.match(rf"\s+[{HEB}]", window[m.end():]))]
    return found[-1] if found else ""


def _branch_places(ctx: Context, keys: Iterable[str]) -> list[str]:
    """For each number, the place or branch name written just before it (empty when one has none)."""
    places = []
    for key in sorted(keys):
        place = ""
        for p in ctx.pages:
            for raw, start in find_phone_spans(p.text):
                if normalize_phone(raw)[0] != key:
                    continue
                window = p.text[max(0, start - 120): start]
                m = (re.search(rf"סניף\s+([{HEB}\"'׳״\-]+(?:\s[{HEB}]+)?)", window)
                     or re.search(r"([A-Z][a-z]+(?:\s[A-Z][a-z]+)?)\s+(?:branch|location|office|store)", window))
                place = _nearest_city(window) or (m.group(1) if m else "")
                if place:
                    break
            if place:
                break
        places.append(place)
    return places


def check_phone_consistency(ctx: Context) -> Check:
    hits = collect_phone_hits(ctx)
    why = ("AI assistants quote whatever number they find. When your pages disagree, some customers reach a "
           "number nobody answers, and AI tools may trust your details less.",
           "עוזרי AI מצטטים את המספר שהם מוצאים. כשהעמודים לא מסכימים, חלק מהלקוחות מגיעים למספר שאף אחד לא "
           "עונה בו, וכלי AI עלולים לסמוך פחות על הפרטים שלכם.")
    if not hits:
        return _check("phone_consistency", "info", ("No phone numbers found to compare.",
                                                    "לא נמצאו מספרי טלפון להשוואה."))
    where, where_he = phone_where(ctx, hits), phone_where(ctx, hits, "he")
    tail, tail_he = " Where each number appears: " + where, " איפה כל מספר מופיע: " + where_he
    bad = list({(h.channel, h.page, h.raw): h for h in hits if h.problem}.values())
    if bad:
        found = " ".join(f"The {CHANNEL_WORDS[h.channel]} on {page_label(ctx, h.page)} {h.problem}." for h in bad[:3])
        found_he = " ".join(f"{CHANNEL_WORDS_HE[h.channel]} {_b(page_label(ctx, h.page, 'he'))}: {he_phrase(h.problem)}."
                            for h in bad[:3])
        return _check("phone_consistency", "fail", (found + tail, found_he + tail_he), why,
                      ("Correct the number in the link (or in your business data). Until then that button "
                       "opens a call or chat with a number that doesn't exist.",
                       "תקנו את המספר בקישור (או בנתוני העסק). עד אז הכפתור פותח שיחה או צ'אט עם מספר שלא קיים."))
    problems, problems_he, conflict_keys = [], [], set()
    for channels, word, word_he in (({"whatsapp"}, "WhatsApp numbers", "מספרי וואטסאפ"),
                                    ({"call", "text"}, "phone numbers", "מספרי טלפון")):
        d = _disjoint_pages(hits, channels)
        if d:
            pa, ka, pb, kb = d
            shown = lambda ks: sorted({h.display for h in hits if h.key in ks})  # noqa: E731
            problems.append(f"Different {word} on different pages: {page_label(ctx, pa)} uses "
                            f"{_human_list(shown(ka))}, but {page_label(ctx, pb)} uses {_human_list(shown(kb))}.")
            problems_he.append(f"{word_he} שונים בעמודים שונים: {_b(page_label(ctx, pa, 'he'))} מופיע "
                               f"{_he_list(shown(ka))}, אבל {_b(page_label(ctx, pb, 'he'))} מופיע {_he_list(shown(kb))}.")
            conflict_keys |= ka | kb
    visible = {h.key for h in hits if h.channel in ("call", "whatsapp", "text")}
    for ch in ("description", "schema"):
        hidden = {h.key: h.display for h in hits if h.channel == ch and h.key not in visible}
        if hidden and visible:
            problems.append(f"Your {CHANNEL_WORDS[ch]} gives {_human_list(list(hidden.values()))}, which isn't "
                            "on the pages themselves.")
            problems_he.append(f"ב{CHANNEL_WORDS_HE[ch]} מופיע {_he_list(list(hidden.values()))}, וזה לא המספר "
                               "שמופיע בעמודים עצמם.")
            conflict_keys |= set(hidden) | visible
    if problems:
        places = _branch_places(ctx, conflict_keys) if BRANCH_RE.search(ctx.all_text) else []
        if places and all(places) and len(set(places)) == len(places):
            return _check("phone_consistency", "info",
                          (f"Several numbers, but your site mentions branches and each number is written next to a "
                           f"different place ({_human_list(places)}), so this looks like one number per branch."
                           + tail,
                           f"יש כמה מספרים, אבל באתר מוזכרים סניפים וכל מספר כתוב ליד מקום אחר ({_he_list(places)}), "
                           "כך שזה נראה כמו מספר לכל סניף." + tail_he),
                          fix=("Fine as it is. Make sure each branch's number also appears in that branch's "
                               "Google Business Profile.",
                               "זה בסדר כמו שזה. ודאו שהמספר של כל סניף מופיע גם בפרופיל העסק של אותו סניף בגוגל."))
        return _check("phone_consistency", "warn", (" ".join(problems) + tail, " ".join(problems_he) + tail_he), why,
                      ("Pick one main number and one WhatsApp number, and use them in every button, the page "
                       "text, your page description and your business data. If two numbers are both right "
                       "(say, sales and service), label each one.",
                       "בחרו מספר ראשי אחד ומספר וואטסאפ אחד, והשתמשו בהם בכל כפתור, בטקסט, בתיאור העמוד ובנתוני "
                       "העסק. אם שני מספרים נכונים (למשל מכירות ושירות), כתבו ליד כל אחד למה הוא מיועד."))
    n = len({h.key for h in hits})
    return _check("phone_consistency", "pass",
                  (("The same number is used everywhere. " if n == 1 else f"{n} numbers, each used consistently. ")
                   + where,
                   ("אותו מספר מופיע בכל מקום. " if n == 1 else f"{n} מספרים, וכל אחד מהם מופיע באופן עקבי. ")
                   + where_he))


SECOND_LEVEL = {"co", "org", "net", "ac", "gov", "muni", "ltd", "com", "edu", "k12", "plc"}
GENERIC_NAME_RE = re.compile(r"^(?:home|home ?page|welcome|index|untitled|main|דף הבית|עמוד הבית|בית|ראשי|דף ראשי)$", re.I)
FILENAME_ALT_RE = re.compile(r"\.(?:png|jpe?g|gif|svg|webp|avif)$|^(?:img|image|dsc|photo|logo|לוגו)[-_ ]?\d*$"
                             r"|^[\w\-]+[-_]\d{1,4}$|_edited$", re.I)
EMAIL_RE = re.compile(r"[\w.+-]+@[\w-]+(?:\.[\w-]+)+")
SOCIAL_RE = re.compile(r"(?:^|//|\.)(?:facebook\.com|instagram\.com|linkedin\.com|youtube\.com|tiktok\.com|x\.com"
                       r"|twitter\.com|pinterest\.com)/", re.I)
URLISH_RE = re.compile(r"(?:https?://|www\.)\S+|\b[\w-]+\.(?:co\.il|org\.il|com|net|org|co|biz|info|io)\b", re.I)
_LATIN_RUN = re.compile(r"[A-Za-z][A-Za-z0-9&'’.\-]*(?:\s+[A-Za-z0-9&'’.\-]+)*")
_HEB_RUN = re.compile(rf"[{HEB}][{HEB}0-9\"'׳״\-]*(?:\s+[{HEB}0-9\"'׳״\-]+)*")


def squash(s: str) -> str:
    """Lowercase letters and digits only, so 'Pearl Dental', 'pearl-dental' and 'pearldental' compare equal."""
    return re.sub(rf"[^0-9a-z{HEB}]+", "", (s or "").lower())


def domain_label(url: str) -> str:
    """'https://www.classerica.com/' -> 'classerica', 'pearldental.co.il' -> 'pearldental'."""
    parts = [p for p in host_of(url).split(".") if p]
    if len(parts) > 1:
        parts.pop()                                   # the top-level domain (.com, .il, .shop)
    if len(parts) > 1 and parts[-1] in SECOND_LEVEL:  # .co.il, .org.uk
        parts.pop()
    return parts[-1] if parts else ""


TITLE_SPLIT_RE = re.compile(r"\s+[|\-–—:]\s+")


def title_name_segment(page: Page) -> str:
    """The part of the title that is the business name: the segment that also appears in an h1, else
    the first one that isn't generic ('Home') or a place ('...ברעננה', 'Israel')."""
    segs = [s.strip() for s in TITLE_SPLIT_RE.split(page.title) if s.strip()]
    ok = [s for s in segs if not GENERIC_NAME_RE.match(s) and not find_cities(s)
          and not re.search(r"ישראל|\bisrael\b", s, re.I)]
    h1 = squash(" ".join(h.get_text(" ", strip=True) for h in page.soup.find_all("h1")))
    return next((s for s in ok if squash(s) and squash(s) in h1), ok[0] if ok else (segs[0] if segs else ""))


def is_logo(img: Tag) -> bool:
    attrs = " ".join(str(img.get(a) or "") for a in ("alt", "src", "class", "id", "data-src"))
    return bool(re.search(r"logo|לוגו", attrs, re.I))


BARE_LABEL = "bare web address"   # business_names() source: a run-together domain label, not a name we show
# A domain label that ends in one of these words is two words run together ('tellerbakery', 'acmeplumbing'):
# capitalizing it ('Tellerbakery') would invent a name, so it isn't used as one.
CATEGORY_SUFFIXES = (
    "bakery", "bakeries", "plumbing", "plumber", "plumbers", "dental", "dentist", "dentistry", "clinic", "lawyer",
    "lawyers", "legal", "cafe", "coffee", "pizza", "pizzeria", "sushi", "burger", "burgers", "grill", "kitchen",
    "kitchens", "restaurant", "shop", "store", "studio", "design", "designs", "media", "group", "service",
    "services", "solutions", "construction", "electric", "electrical", "cleaning", "moving", "movers", "garden",
    "gardens", "flowers", "florist", "motors", "travel", "tours", "realty", "homes", "insurance", "beauty", "salon",
    "fitness", "yoga", "pilates", "photo", "photography", "printing", "doors", "windows", "furniture", "optics",
    "foods", "wines", "winery", "brewery", "hvac", "roofing", "painting", "locksmith", "catering", "events",
    "consulting", "accounting", "marketing", "tech", "pets", "auto", "cars", "spa", "law", "bar",
)


def run_together(label: str) -> bool:
    """'tellerbakery' -> True (teller + bakery); 'classerica', 'lawdin' -> False."""
    return any(label.endswith(w) and len(label) - len(w) >= 3 for w in CATEGORY_SUFFIXES)


def is_web_address(ctx: Context, text: str) -> bool:
    """'www.example.co.il', 'https://x.com/' or this site's own host name: an address, not a business name."""
    host = host_of(ctx.home.url if ctx.home else ctx.snap.requested_url)
    t = text.strip().lower().rstrip("/")
    return bool(URLISH_RE.fullmatch(t)) or (bool(host) and t.removeprefix("www.") == host.removeprefix("www."))


def site_spelling(ctx: Context, label: str) -> str:
    """How the site itself writes a domain label in readable text: 'tellerbakery' -> 'Teller Bakery' when a
    title, heading, image alt or the page text has it with a capital letter. '' when it doesn't."""
    rx = re.compile(r"(?<![A-Za-z])" + r"[\s\-]?".join(map(re.escape, label)) + r"(?![A-Za-z])", re.I)
    texts = [p.title for p in ctx.pages] + [URLISH_RE.sub(" ", EMAIL_RE.sub(" ", ctx.all_text))]
    texts += [str(i.get("alt") or "") for p in ctx.pages for i in p.soup.find_all("img")]
    for text in texts:
        for m in rx.finditer(text):
            if re.search("[A-Z]", m.group()):
                return m.group()
    return ""


def business_names(ctx: Context) -> dict[str, tuple[str, str]]:
    """{'he': (name, where we got it), 'en': (...)}: the business name in Hebrew and in Latin letters,
    from schema.org names, the site-name tag, the homepage title and the logo's alt text. Otherwise the
    web address's label, spelled as the site writes it ('Teller Bakery'), or, when the site also uses it in
    an email address, logo or social link, capitalized ('classerica' -> 'Classerica', source 'web address').
    A run-together label ('tellerbakery') stays as it is (source BARE_LABEL): it's not a name we show or put
    in snippets (see real_names), but the name check still reports it."""
    def make():
        cands: list[tuple[str, str]] = []
        for it in ctx.schema.items:
            if set(schema_types(it)) & (ORG_TYPES | {"WebSite"}) or any(is_local_business(x) for x in schema_types(it)):
                for k in ("name", "alternateName", "legalName"):
                    vals = it.get(k) if isinstance(it.get(k), list) else [it.get(k)]
                    cands += [(v, "business data") for v in vals if isinstance(v, str)]
        if ctx.home is not None:
            cands.append((meta_content(ctx.home, prop="og:site_name"), "site name tag"))
            seg = title_name_segment(ctx.home)
            if seg:
                cands.append((seg, "page title"))
            cands += [(str(img.get("alt") or ""), "logo") for img in ctx.home.soup.find_all("img")
                      if is_logo(img) and not FILENAME_ALT_RE.search(str(img.get("alt") or "").strip())]
        out: dict[str, tuple[str, str]] = {}
        for text, src in cands:
            # Some sites (WordPress SEO plugins) store 'עו\"ד' with a stray backslash; a name cut there is 'עו'.
            text = re.sub(r"\\+([\"'׳״])", r"\1", (text or "")).strip()
            if not text or GENERIC_NAME_RE.match(text) or is_web_address(ctx, text):
                continue
            for lang, rx in (("he", _HEB_RUN), ("en", _LATIN_RUN)):
                m = rx.search(text)
                if lang not in out and m and len(squash(m.group())) >= 2 and not GENERIC_NAME_RE.match(m.group()):
                    out[lang] = (m.group().strip(" -'’"), src)
        label = domain_label(ctx.home.url if ctx.home else ctx.snap.requested_url)
        if "en" not in out and label.isalpha() and len(label) >= 3:
            spelled = site_spelling(ctx, label)
            if spelled:
                out["en"] = (spelled, "page text")
            elif any(re.search(rf"(?<![a-z]){label}(?![a-z])", e.lower()) for e in name_off_text_places(ctx)):
                out["en"] = (label, BARE_LABEL) if run_together(label) else (label.capitalize(), "web address")
        return out
    return _cached(ctx, "names", make)


def real_names(ctx: Context) -> dict[str, tuple[str, str]]:
    """business_names() without a run-together web-address label: we don't turn 'tellerbakery' into a name."""
    return {k: v for k, v in business_names(ctx).items() if v[1] != BARE_LABEL}


def name_off_text_places(ctx: Context) -> list[str]:
    """Places a name can hide outside readable text: email addresses, logo files / alt text, social links."""
    out = []
    for p in ctx.pages:
        out += EMAIL_RE.findall(p.text)
        for a in p.soup.find_all("a", href=True):
            href = str(a["href"])
            if href.lower().startswith("mailto:"):
                out.append(unquote(href[7:]).split("?")[0])
            elif SOCIAL_RE.search(href):
                out.append(href)
        out += [str(img.get("src") or "") + " " + str(img.get("alt") or "") for img in p.soup.find_all("img") if is_logo(img)]
    return list(dict.fromkeys(out))


def readable_places(ctx: Context) -> dict[str, str]:
    """Readable text by place (titles, headings, page text without emails/links, schema names), squashed."""
    def make():
        titles = " ".join(p.title for p in ctx.pages)
        heads = " ".join(h.get_text(" ", strip=True) for p in ctx.pages for h in p.soup.find_all(list(HEADING_TAGS)))
        body = URLISH_RE.sub(" ", EMAIL_RE.sub(" ", ctx.all_text))
        names = " ".join(str(it.get(k)) for it in ctx.schema.items for k in ("name", "alternateName", "legalName")
                         if it.get(k) and (set(schema_types(it)) & (ORG_TYPES | {"WebSite"})
                                           or any(is_local_business(x) for x in schema_types(it))))
        return {"page titles": squash(titles), "headings": squash(heads), "page text": squash(body),
                "business data (schema.org)": squash(names)}
    return _cached(ctx, "readable", make)


def check_name_in_text(ctx: Context) -> Check:
    names = business_names(ctx)
    why = ("AI assistants match your business by its name. If a name only appears in your logo image, web address "
           "or email, people who search for it (or ask an AI about it) may not find you.",
           "עוזרי AI מזהים עסק לפי השם שלו. אם שם מופיע רק בלוגו, בכתובת האתר או במייל, מי שמחפש אותו (או שואל "
           "עליו עוזר AI) עלול לא למצוא אתכם.")
    if not names:
        return _check("name_in_text", "info", ("We couldn't work out the business name from the site.",
                                               "לא הצלחנו לזהות את שם העסק מתוך האתר."))
    places = readable_places(ctx)
    place_he = {"page titles": "כותרות העמודים", "headings": "הכותרות", "page text": "הטקסט",
                "business data (schema.org)": "נתוני העסק (schema.org)"}
    lang_word = {"he": "Hebrew", "en": "English"}
    lang_he = {"he": "בעברית", "en": "באנגלית"}
    ok, missing, ok_he, missing_he = [], [], [], []
    for lang, (name, src) in names.items():
        # A bare web-address label isn't a name we know: 'the name in your web address', as written there.
        who, who_he = ((f"The name in your web address (“{name}”)", f"השם שבכתובת האתר (“{name}”)") if src == BARE_LABEL
                       else (f"Your {lang_word[lang]} name “{name}”", f"השם {lang_he[lang]} “{name}”"))
        where = [pl for pl, text in places.items() if squash(name) in text]
        if where:
            ok.append(f"{who} is in your {_human_list(where[:3])}.")
            ok_he.append(f"{who_he} מופיע {_he_in(_he_list([place_he[w] for w in where[:3]]))}.")
        else:
            hidden = [e for e in name_off_text_places(ctx) if squash(name) in squash(e)]
            spots, spots_he = [], []
            if squash(name) == squash(domain_label(ctx.home.url if ctx.home else ctx.snap.requested_url)):
                spots.append("web address")
                spots_he.append("כתובת האתר")
            if any("@" in h for h in hidden):
                email = next(h for h in hidden if '@' in h)
                spots.append(f"email address ({email})")
                spots_he.append(f"כתובת המייל ({email})")
            if any(SOCIAL_RE.search(h) for h in hidden):
                spots.append("social media links")
                spots_he.append("הקישורים לרשתות החברתיות")
            if any("@" not in h and not SOCIAL_RE.search(h) for h in hidden):
                spots.append("logo")
                spots_he.append("הלוגו")
            missing.append(f"{who} appears only in your "
                           f"{_human_list(spots or ['logo image'])}, not in any text AI tools read.")
            missing_he.append(f"{who_he} מופיע רק {_he_in(_he_list(spots_he or ['תמונת הלוגו']))}, "
                              "ולא בשום טקסט שכלי AI קוראים.")
    img_notes, img_he = [], []
    for img in (ctx.home.soup.find_all("img") if ctx.home else []):
        if is_logo(img):
            alt = str(img.get("alt") or "").strip()
            if not alt:
                img_notes.append("Your logo image has no alt text.")
                img_he.append("לתמונת הלוגו אין טקסט חלופי (alt).")
            elif FILENAME_ALT_RE.search(alt):
                img_notes.append(f"Your logo's alt text is just the file name ('{alt}').")
                img_he.append(f"הטקסט החלופי (alt) של הלוגו הוא רק שם הקובץ ('{alt}').")
            break
    brand_imgs = [a for p in ctx.pages[:1] for a in p.soup.find_all("a", href=True)
                  if re.search(r"/(?:brands?|מותגים|מותג)/", unquote(str(a["href"])), re.I) and a.find("img")
                  and not a.get_text(" ", strip=True)]
    no_alt = [a for a in brand_imgs if not str(a.find("img").get("alt") or "").strip()
              or FILENAME_ALT_RE.search(str(a.find("img").get("alt") or "").strip())]
    if len(no_alt) >= 2:
        example = unquote(urlsplit(str(no_alt[0]['href'])).path)
        img_notes.append(f"{len(no_alt)} brand images have no meaningful alt text (e.g. "
                         f"{example}), so the brand names are only in pictures.")
        img_he.append(f"ל-{len(no_alt)} תמונות של מותגים אין טקסט חלופי עם משמעות (למשל {example}), כך ששמות "
                      "המותגים מופיעים רק בתמונות.")
    found = (" ".join(missing + ok + img_notes), " ".join(missing_he + ok_he + img_he))
    fix = ("Write your name in every language you use at least once in the page text (the footer is a good place), "
           "e.g. 'Name in Hebrew (Name in English)'. Give your logo alt text with the name, and give each brand "
           "image the brand's name as alt text.",
           "כתבו את שם העסק בכל שפה שאתם משתמשים בה לפחות פעם אחת בטקסט של האתר (הפוטר הוא מקום טוב), למשל "
           "'השם בעברית (השם באנגלית)'. תנו ללוגו טקסט חלופי (alt) עם השם, ולכל תמונת מותג את שם המותג.")
    if missing:
        return _check("name_in_text", "fail" if not ok else "warn", found, why, fix)
    return _check("name_in_text", "warn" if img_notes else "pass", found, why if img_notes else "",
                  fix if img_notes else "")


def map_links(pages: list[Page]) -> list[str]:
    out = []
    for p in pages:
        for a in p.soup.find_all("a", href=True):
            if MAPS_RE.search(str(a["href"]).strip()):
                out.append(str(a["href"]))
        for fr in p.soup.find_all("iframe"):
            src = str(fr.get("src") or fr.get("data-src") or "")
            if MAPS_RE.search(src):
                out.append(src)
    return out


def check_address(ctx: Context) -> Check:
    found, found_he = [], []
    if _has_address_value(ctx.schema.merged.get("address")):
        found.append("in your business data")
        found_he.append("בנתוני העסק")
    if any(len(a.get_text(" ", strip=True).split()) >= 2 for p in ctx.pages for a in p.soup.find_all("address")):
        found.append("in an address block")
        found_he.append("בבלוק כתובת")
    if map_links(ctx.pages):
        found.append("as a map link")
        found_he.append("כקישור למפה")
    m = STREET_RE.search(ctx.all_text)
    if m:
        found.append(f"in the text ({m.group().strip()[:60]})")
        found_he.append(f"בטקסט ({m.group().strip()[:60]})")
    if not found and ctx.profile.service_area_counts_as_address:
        towns = service_area_towns(ctx.all_text) or _schema_area(ctx.schema.merged)
        po_box = PO_BOX_RE.search(ctx.all_text)
        if len(towns) >= 2 or (towns and po_box):
            return _check("address", "pass", (f"Service area listed ({', '.join(towns[:6])})"
                          + (f" and a PO box ({po_box.group()})" if po_box else "")
                          + ". For a business that comes to the customer, that's enough.",
                          f"מופיע אזור שירות ({', '.join(towns[:6])})" + (f" ותא דואר ({po_box.group()})" if po_box else "")
                          + ". לעסק שמגיע אל הלקוח, זה מספיק."))
        if po_box:
            return _check("address", "warn",
                          (f"Only a PO box ({po_box.group()}), and no list of the towns you serve.",
                           f"יש רק תא דואר ({po_box.group()}), בלי רשימה של הערים שאתם משרתים."),
                          ("AI tools answer 'plumber near me' by matching towns. A PO box doesn't say where you work.",
                           "כלי AI עונים על 'אינסטלטור קרוב אליי' לפי ערים. תא דואר לא אומר איפה אתם עובדים."),
                          ("List the towns or areas you serve on the homepage or contact page, e.g. 'We serve "
                           "Ra'anana, Kfar Saba and Herzliya'.",
                           "כתבו בדף הבית או בדף יצירת הקשר את הערים או האזורים שאתם משרתים, למשל 'אנחנו עובדים "
                           "ברעננה, כפר סבא והרצליה'."))
    return _check("address", "pass" if found else "warn",
                  (("Address found " + _human_list(found) + ".", "הכתובת מופיעה " + _he_list(found_he) + ".")
                   if found else ("We couldn't detect a street address or map link.",
                                  "לא מצאנו כתובת או קישור למפה.")),
                  ("Questions like 'print shop near me' are about location. AI tools need to know where you are.",
                   "שאלות כמו 'בית דפוס קרוב אליי' הן שאלות על מיקום. כלי AI צריכים לדעת איפה אתם."),
                  ("Show your full address on the contact page and footer, and embed a map. "
                   "If you serve customers at their location, list the towns or areas you cover.",
                   "כתבו את הכתובת המלאה בדף יצירת הקשר ובפוטר, והוסיפו מפה. אם אתם מגיעים אל הלקוחות, כתבו את "
                   "הערים או האזורים שאתם מכסים."))


def _schema_area(merged: dict) -> list[str]:
    """Town names from schema.org areaServed (strings or {'name': ...} items)."""
    v = merged.get("areaServed")
    vals = v if isinstance(v, list) else [v] if v else []
    out = []
    for x in vals:
        name = x.get("name") if isinstance(x, dict) else x
        if isinstance(name, str) and name.strip():
            out.append(name.strip())
    return out


def _schema_hours(merged: dict) -> str:
    v = merged.get("openingHours") or merged.get("openingHoursSpecification")
    if not v:
        return ""
    if isinstance(v, list) and all(isinstance(x, str) for x in v):
        return ", ".join(v)
    if isinstance(v, str):
        return v
    return "opening hours data"


def check_hours(ctx: Context) -> Check:
    visible = find_hours(ctx.all_text)
    hidden = _schema_hours(ctx.schema.merged)
    why = ("'Is it open now?' and 'open on Saturday?' are common questions AI tools try to answer.",
           "'האם הם פתוחים עכשיו?' ו'פתוחים בשישי?' הן שאלות נפוצות שכלי AI מנסים לענות עליהן.")
    fix = ("List your hours for each day on the contact page or footer, e.g. 'Mon-Fri 9:00-18:00, Sat 10:00-14:00'. "
           "Keep them identical to your Google Business Profile.")
    fix_he = ("כתבו את השעות של כל יום בדף יצירת הקשר או בפוטר, למשל 'א'-ה' 9:00-18:00, ו' 9:00-13:00'. "
              "שמרו אותן זהות לשעות בפרופיל העסק בגוגל.")
    if visible:
        return _check("hours", "pass", (f"Opening hours found ({visible[:60]}).",
                                        f"נמצאו שעות פתיחה ({visible[:60]})."))
    if hidden:
        default = bool(re.search(r"(?:mo|monday)[^0-9]*(?:su|sunday)[^0-9]*09:00\s*-\s*17:00", hidden, re.I))
        return _check("hours", "warn",
                      (f"Hours appear only in hidden business data ({hidden[:80]}), not on the page."
                       + (" This looks like a plugin's default value, so it may be wrong." if default else ""),
                       "השעות מופיעות רק בנתוני העסק המוסתרים ("
                       + ("נתוני שעות" if hidden == "opening hours data" else hidden[:80]) + "), ולא בעמוד עצמו."
                       + (" זה נראה כמו ערך ברירת מחדל של תוסף, כך שייתכן שהוא שגוי." if default else "")),
                      why, ("Check that the hours in your SEO plugin are right, and " + fix[0].lower() + fix[1:],
                            "בדקו שהשעות בתוסף ה-SEO נכונות, ו" + fix_he))
    return _check("hours", "fail", ("No opening hours found on the pages we scanned.",
                                    "לא מצאנו שעות פתיחה בעמודים שבדקנו."), why, (fix, fix_he))


def link_labels(ctx: Context) -> dict[str, str]:
    """url_key -> the first non-empty link text pointing there, over all scanned pages."""
    def make():
        out: dict[str, str] = {}
        for p in ctx.pages:
            for a in p.soup.find_all("a", href=True):
                u = clean_link(p.url, a["href"])
                text = a.get_text(" ", strip=True)
                if u and text and url_key(u) not in out:
                    out[url_key(u)] = text
        return out
    return _cached(ctx, "link_labels", make)


def product_evidence(ctx: Context, lang: str = "en") -> list[str]:
    """Signs that the site lists products or a catalog (a shop's or manufacturer's 'services')."""
    he = lang == "he"
    ev = []
    if PRODUCT_SCHEMA_TYPES & ctx.schema.types:
        ev.append("נתוני מוצרים (schema.org Product)" if he else "product data (schema.org Product)")
    prod = [p.url for p in ctx.pages[1:] if PRODUCT_PATH_RE.search(unquote(urlsplit(p.url).path))]
    if prod:
        path = unquote(urlsplit(prod[0]).path)
        ev.append(f"עמודי מוצרים ({path})" if he else f"product pages ({path})")
    sections = ctx_catalog_sections(ctx)
    if sections:
        labels = link_labels(ctx)
        home = ctx.home.url if ctx.home else ctx.snap.requested_url
        named = []
        for seg, urls in sorted(sections.items(), key=lambda kv: -len(kv[1]))[:4]:
            label = labels.get(url_key(urljoin(home, "/" + seg)), "") or f"/{seg}/"
            named.append(f"'{label}' ({he_count(len(urls), 'עמוד', 'עמודים', masc=True)})" if he
                         else f"'{label}' ({en_count(len(urls), 'page')})")
        ev.append("מחלקות בקטלוג: " + ", ".join(named) if he else "catalog sections " + _human_list(named))
    if any(ECOMMERCE_RE.search(p.html) for p in ctx.pages):
        ev.append("חנות אונליין" if he else "an online shop")
    return ev


MENU_NAV_WORDS = 40       # a <nav> with this much text outside its links is a page section, not a menu
SECTION_CLASS_RE = re.compile(r"elementor-(?:section|container|column|widget-wrap)|\be-con\b", re.I)


def nav_is_menu(nav: Tag) -> bool:
    """A real menu: mostly links. Page builders (Elementor) can wrap whole page sections in <nav>; those,
    or a <nav> with MENU_NAV_WORDS+ words outside its links, are content."""
    cls = " ".join(nav.get("class") or [])
    if SECTION_CLASS_RE.search(cls) and "nav-menu" not in cls:
        return False
    words = sum(len(str(t).split()) for t in nav.find_all(string=True)
                if t.find_parent("a") is None and t.parent is not None and t.parent.name not in _SKIP_TEXT_TAGS)
    return words < MENU_NAV_WORDS


def _skip_heading(el: Tag) -> bool:
    """A heading in a form, footer or menu isn't a section of the page (a heading in a big <nav> is)."""
    return any(par.name in ("form", "label", "legend", "footer", "select", "option")
               or (par.name == "nav" and nav_is_menu(par)) for par in [el, *el.parents] if isinstance(par, Tag))


def services_menu(ctx: Context) -> tuple[str, int] | None:
    """(label, n): a services or products menu item ('Services', 'השירותים שלנו', 'מוצרים', 'Menu') whose
    dropdown links to 3+ other pages of the site. 'Main menu' / 'תפריט ניווט' don't count, and neither
    does a 'Menu' button that holds the whole menu (its dropdown links to the homepage)."""
    def make():
        home = ctx.home.url if ctx.home else ctx.snap.requested_url
        for p in ctx.pages:
            for li in p.soup.find_all("li"):
                first = li.find(["a", "span", "button"])
                label = first.get_text(" ", strip=True) if first is not None else ""
                if not label or len(label.split()) > 4 or not is_service_label(label):
                    continue
                own = first if first.name == "a" else first.find_parent("a")
                targets = set()
                for a in li.find_all("a", href=True):
                    u = clean_link(p.url, a["href"]) if a is not own else None
                    if u and same_site(u, home):
                        targets.add(url_key(u))
                if url_key(home) in targets:
                    continue
                if len(targets) >= 3:
                    return label[:60], len(targets)
        return None
    return _cached(ctx, "services_menu", make)


def check_services(ctx: Context) -> Check:
    service_pages = [p.url for p in ctx.pages if is_service_path(p.url)]
    headings = [t for p in ctx.pages for h in p.soup.find_all(["h1", "h2", "h3", "h4"])
                # a section title, not a sentence; not a newsletter / form prompt
                if len((t := h.get_text(" ", strip=True)).split()) <= 6 and is_service_label(t)
                and not FAQ_NOT_A_QUESTION_RE.search(t) and not _skip_heading(h)]
    menu = services_menu(ctx)
    if service_pages:
        n = len(service_pages)
        return _check("services", "pass", (f"Services described on {en_count(n, 'page')}.",
                                           "השירותים מתוארים " + ("בעמוד אחד." if n == 1 else f"ב-{n} עמודים.")))
    if menu:
        return _check("services", "pass", (f"Your '{menu[0]}' menu links to {menu[1]} pages.",
                                           f"בתפריט '{menu[0]}' יש קישורים ל-{menu[1]} עמודים."))
    if headings:
        return _check("services", "pass", (f"Services or products section found ('{headings[0][:60]}').",
                                           f"נמצא חלק של שירותים או מוצרים ('{headings[0][:60]}')."))
    if ctx.profile.products_count_as_services:
        ev = product_evidence(ctx)
        if ev:
            return _check("services", "pass", ("Your products are spelled out: " + _human_list(ev) + ".",
                                               "המוצרים שלכם מפורטים: " + "; ".join(product_evidence(ctx, "he")) + "."))
    return _check("services", "fail", ("No clear services or products section found.",
                                       "לא מצאנו חלק ברור שמפרט שירותים או מוצרים."),
                  ("AI tools match businesses to specific requests, like 'same-day poster printing'. "
                   "If a service isn't written down, you won't be matched to it.",
                   "כלי AI מתאימים עסקים לבקשות מדויקות, כמו 'הדפסת פוסטרים באותו יום'. אם שירות לא כתוב באתר, "
                   "לא יתאימו אתכם אליו."),
                  ("Create a services page listing each service in plain words, with a sentence or two on each.",
                   "צרו עמוד שירותים שמפרט כל שירות במילים פשוטות, עם משפט או שניים על כל אחד."))


def check_prices(ctx: Context) -> Check:
    prices = find_prices(ctx.all_text)
    has_range = has_price_range(ctx.all_text)
    ok = len(prices) >= 3 or has_range
    shown = ", ".join(prices[:5])
    one = len(prices) == 1
    found = ((("1 price found" if one else f"{len(prices)} different prices found") + f" ({shown})"
              + (", including a price range." if has_range else "."),
              ("נמצא מחיר אחד" if one else f"נמצאו {len(prices)} מחירים שונים") + f" ({shown})"
              + (", כולל טווח מחירים." if has_range else "."))
             if prices else ("No prices found.", "לא נמצאו מחירים."))
    return _check("prices", "pass" if ok else "warn", found,
                  ("People often ask AI tools 'how much does it cost to...'. Businesses with visible prices "
                   "are easier to recommend for those questions.",
                   "אנשים שואלים כלי AI הרבה 'כמה עולה...'. קל יותר להמליץ על עסק שהמחירים שלו מופיעים באתר."),
                  ("Add starting prices or ranges for your main services, e.g. 'B&W copies from $0.10 per page'.",
                   "הוסיפו מחירי 'החל מ-' או טווחי מחירים לשירותים העיקריים, למשל 'צילום שחור-לבן החל מ-30 אגורות לעמוד'."))


def _is_question_text(t: str) -> bool:
    t = t.strip().strip("\"'״׳ ")
    return 3 <= len(t) <= 250 and t.endswith(("?", "؟")) and not FAQ_NOT_A_QUESTION_RE.search(t)


def _skip_question(el: Tag) -> bool:
    return any(par.name in ("form", "label", "legend", "nav", "footer", "select", "option")
               for par in [el, *el.parents] if isinstance(par, Tag))


def _answer_words(q: Tag, limit: int = 15, max_nodes: int = 600) -> int:
    return len(_answer_text(q, limit, max_nodes).split())


def _answer_text(q: Tag, limit: int = 15, max_nodes: int = 600) -> str:
    """The text after a question, up to `limit` words or the next question / heading."""
    inside = {id(d) for d in q.descendants}
    words: list[str] = []
    for n, el in enumerate(q.next_elements):
        if n > max_nodes:
            break
        if id(el) in inside:
            continue
        if isinstance(el, Tag):
            if el.name in HEADING_TAGS or el.name in ("summary", "dt", "form", "footer", "nav"):
                break
            if el.name in ("button", "strong", "b") and _is_question_text(el.get_text(" ", strip=True)):
                break
            continue
        if type(el) is NavigableString and not any(isinstance(p, Tag) and p.name in _SKIP_TEXT_TAGS
                                                   for p in el.parents):
            words += el.split()
            if len(words) >= limit:
                break
    return " ".join(words[:limit])


def faq_qa(page: Page, max_words: int = 80) -> list[tuple[str, str]]:
    """(question, answer text) for the questions faq_pairs() finds on the page."""
    out = {}
    for el in list(page.soup.find_all(QUESTION_TAGS)) + list(page.soup.find_all(class_=QUESTION_CLASS_RE)):
        q = re.sub(r"\s+", " ", el.get_text(" ", strip=True))
        if q in out or not _is_question_text(q) or _skip_question(el):
            continue
        answer = _answer_text(el, max_words)
        if len(answer.split()) >= 15:
            out[q] = answer
    return list(out.items())


def collect_faq(ctx: Context) -> list[tuple[str, str]]:
    """The site's own questions and answers (template questions repeated on most pages left out)."""
    def make():
        per_page = {p.url: faq_qa(p) for p in ctx.pages}
        seen: dict[str, int] = {}
        for qa in per_page.values():
            for q, _ in qa:
                seen[q] = seen.get(q, 0) + 1
        boiler = {q for q, n in seen.items() if n >= 3 and n > len(ctx.pages) / 2}
        pairs = {q: a for qa in per_page.values() for q, a in qa if q not in boiler}
        return list(pairs.items())
    return _cached(ctx, "faq", make)


def faq_pairs(page: Page) -> list[str]:
    """Questions on the page that are followed by a real answer (15+ words)."""
    cands = list(page.soup.find_all(QUESTION_TAGS))
    cands += [el for el in page.soup.find_all(class_=QUESTION_CLASS_RE) if el.name not in QUESTION_TAGS]
    out: dict[str, None] = {}
    for el in cands:
        t = re.sub(r"\s+", " ", el.get_text(" ", strip=True))
        if t in out or not _is_question_text(t) or _skip_question(el):
            continue
        if _answer_words(el) >= 15:
            out[t] = None
    return list(out)


def is_faq_page(page: Page) -> bool:
    path = unquote(urlsplit(page.url).path)
    heads = [page.title] + [h.get_text(" ", strip=True) for h in page.soup.find_all(["h1", "h2"])]
    return bool(FAQ_URL_RE.search(path)) or any(FAQ_HEADING_RE.search(h) for h in heads)


def check_faq(ctx: Context) -> Check:
    why = ("AI assistants answer questions. Pages written as clear questions and answers are the easiest for them to "
           "quote.", "עוזרי AI עונים על שאלות. הכי קל להם לצטט עמודים שכתובים כשאלות ותשובות ברורות.")
    fix = ("Add an FAQ page with 5-10 real questions customers ask, each answered in 2-3 sentences. "
           "For example: 'Can I print from my phone?', 'How fast can you print 100 flyers?'",
           "הוסיפו עמוד שאלות נפוצות עם 5 עד 10 שאלות שלקוחות באמת שואלים, וענו על כל אחת ב-2-3 משפטים. "
           "למשל: 'אפשר להזמין בטלפון?', 'תוך כמה זמן מגיעה ההזמנה?'")
    if "FAQPage" in ctx.schema.types:
        n = sum(len(it.get("mainEntity") or []) if isinstance(it.get("mainEntity"), list) else 1
                for it in ctx.schema.items if "FAQPage" in schema_types(it))
        return _check("faq", "pass", (f"FAQ data found ({en_count(n, 'question')} labeled for machines).",
                                      "נמצאו נתוני שאלות נפוצות ("
                                      + ("שאלה אחת מסומנת" if n == 1 else f"{n} שאלות מסומנות") + " למכונות)."))
    per_page = {p.url: faq_pairs(p) for p in ctx.pages}
    # A question repeated on most pages is template text (a call to action), not an FAQ.
    seen_on: dict[str, int] = {}
    for qs in per_page.values():
        for q in qs:
            seen_on[q] = seen_on.get(q, 0) + 1
    boiler = {q for q, n in seen_on.items() if n >= 3 and n > len(ctx.pages) / 2}
    per_page = {u: [q for q in qs if q not in boiler] for u, qs in per_page.items()}
    pairs = list(dict.fromkeys(q for qs in per_page.values() for q in qs))
    faq_pages = [p for p in ctx.pages if is_faq_page(p)]
    best_url, best = max(per_page.items(), key=lambda kv: len(kv[1]), default=("", []))
    if len(best) >= 3 or any(len(per_page[p.url]) >= 2 for p in faq_pages):
        where = next((p.url for p in faq_pages if len(per_page[p.url]) >= 2), best_url)
        return _check("faq", "pass", (f"{len(pairs)} questions with answers found (for example on {where}).",
                                      f"נמצאו {len(pairs)} שאלות עם תשובות (למשל בעמוד {where})."))
    if faq_pages:
        return _check("faq", "warn",
                      (f"You have an FAQ page ({faq_pages[0].url}), but we couldn't read its questions and answers "
                       "in the page code. They may only appear after JavaScript runs, which many AI crawlers don't do.",
                       f"יש לכם עמוד שאלות נפוצות ({faq_pages[0].url}), אבל לא הצלחנו לקרוא את השאלות והתשובות בקוד "
                       "העמוד. ייתכן שהן מופיעות רק אחרי ש-JavaScript רץ, והרבה סורקי AI לא מריצים אותו."),
                      why, ("Make sure the questions and answers are in the page itself (not loaded by a script or "
                            "inside an embedded widget), and add FAQ structured data (FAQPage).",
                            "ודאו שהשאלות והתשובות כתובות בעמוד עצמו (ולא נטענות בסקריפט או בתוך וידג'ט מוטמע), "
                            "והוסיפו נתונים מובנים של שאלות נפוצות (FAQPage)."))
    if pairs:
        spread = sum(1 for qs in per_page.values() if qs)
        return _check("faq", "warn",
                      (("Only 1 question with an answer found" if len(pairs) == 1
                        else f"Only {len(pairs)} questions with answers found") + f" ('{pairs[0][:60]}')"
                       + (f", spread over {spread} pages rather than grouped as an FAQ." if spread > 1 else "."),
                       ("נמצאה רק שאלה אחת עם תשובה" if len(pairs) == 1 else f"נמצאו רק {len(pairs)} שאלות עם תשובה")
                       + f" ('{pairs[0][:60]}')"
                       + (f", מפוזרות על פני {spread} עמודים ולא מרוכזות בעמוד שאלות נפוצות." if spread > 1 else ".")),
                      why, fix)
    return _check("faq", "fail", ("No FAQ or question-and-answer content found.",
                                  "לא מצאנו שאלות נפוצות או תוכן של שאלות ותשובות."), why, fix)


def check_reviews(ctx: Context) -> Check:
    sd = ctx.schema
    evidence = None
    if any(it.get("aggregateRating") or it.get("review") for it in sd.items) or {"Review", "AggregateRating"} & sd.types:
        evidence = ("Review data found.", "נמצאו נתוני ביקורות.")
    if not evidence:
        for p in ctx.pages:
            h = next((h.get_text(" ", strip=True) for h in p.soup.find_all(["h1", "h2", "h3", "h4"])
                      if REVIEW_HEADING_RE.search(h.get_text(" ", strip=True))), None)
            if h:
                evidence = (f"Reviews or testimonials section found ('{h[:60]}').",
                            f"נמצא חלק של ביקורות או המלצות ('{h[:60]}').")
                break
    if not evidence:
        m = REVIEW_TEXT_RE.search(ctx.all_text)
        if m:
            evidence = (f"Ratings shown on the site ('{m.group()}').", f"באתר מוצג דירוג ('{m.group()}').")
    if not evidence:
        for p in ctx.pages:
            if p.soup.find(class_=REVIEW_CLASS_RE) or any(
                    REVIEW_EMBED_RE.search(str(t.get("src") or "")) for t in p.soup.find_all(["script", "iframe"])):
                evidence = ("A reviews or rating widget is on the site.", "באתר יש וידג'ט של ביקורות או דירוג.")
                break
    return _check("reviews", "pass" if evidence else "warn",
                  evidence or ("No reviews or testimonials found on the site.", "לא מצאנו באתר ביקורות או המלצות."),
                  ("AI tools lean on what customers say when deciding who to recommend.",
                   "כלי AI נשענים על מה שלקוחות אומרים כשהם מחליטים על מי להמליץ."),
                  ("Ask happy customers for Google reviews, and show a few short testimonials on your homepage.",
                   "בקשו מלקוחות מרוצים ביקורת בגוגל, והציגו כמה המלצות קצרות בדף הבית."))


TITLE_LIMIT, DESC_LIMIT = 65, 170     # a little over what search results show (about 60 and 155)


def meta_problems(ctx: Context, lang: str = "en") -> list[str]:
    """What's wrong with the homepage title and meta description, in plain words (English or Hebrew)."""
    he = lang == "he"
    title, desc = ctx.home.title.strip(), meta_content(ctx.home)
    out = []
    segs = [s for s in re.split(r"\s+[|\-–—:]\s+", title) if s.strip()]
    if not title:
        out.append("אין כותרת לעמוד" if he else "there's no page title")
    elif all(GENERIC_NAME_RE.match(s.strip()) for s in segs):
        out.append(f"כותרת העמוד ('{title}') כללית מדי" if he else f"the page title ('{title}') is generic")
    else:
        if len(title) > TITLE_LIMIT:
            out.append(f"כותרת העמוד ארוכה ({len(title)} תווים, ובתוצאות החיפוש מוצגים בערך 60)" if he else
                       f"the page title is long ({len(title)} characters; about 60 show in search results)")
        names = [n for n, _ in business_names(ctx).values()]
        if names and not any(squash(n) in squash(title) for n in names):
            out.append("שם העסק לא מופיע בכותרת העמוד" if he else "the page title doesn't mention your business name")
    if not desc:
        out.append("אין תיאור לעמוד (meta description)" if he else "there's no page description (meta description)")
    elif len(desc) < 50:
        out.append(f"תיאור העמוד קצר מאוד ({len(desc)} תווים)" if he else
                   f"the page description is very short ({len(desc)} characters)")
    elif len(desc) > DESC_LIMIT:
        out.append(f"תיאור העמוד ארוך ({len(desc)} תווים, ובתוצאות החיפוש מוצגים בערך 155)" if he else
                   f"the page description is long ({len(desc)} characters; about 155 show in search results)")
    return out


def check_meta(ctx: Context) -> Check:
    title = ctx.home.title
    problems = meta_problems(ctx)
    if not problems:
        return _check("meta", "pass", (f"Title: “{title[:70]}”", f"כותרת: “{title[:70]}”"))
    found = _human_list(problems)
    found_he = _he_list(meta_problems(ctx, "he"))
    name = guess_business_name(ctx.home)
    return _check("meta", "warn", (found[:1].upper() + found[1:] + ".", found_he + "."),
                  ("The title and summary are often the first thing a search or AI tool reads about a page.",
                   "הכותרת והתיאור הם בדרך כלל הדבר הראשון שכלי חיפוש או AI קורא על עמוד."),
                  (f"Use a title like '{name or 'Your Business'} | What you do in Your Town' "
                   "(up to about 60 characters), and a one- or two-sentence summary of what you offer and where "
                   "(up to about 155). A suggestion is in the HTML report.",
                   f"כתבו כותרת כמו '{name or 'שם העסק'} | מה אתם עושים ובאיזו עיר' (עד 60 תווים בערך), ותיאור של "
                   "משפט או שניים על מה שאתם מציעים ואיפה (עד 155 תווים בערך). יש הצעה מוכנה בדוח."))


def check_headings(ctx: Context) -> Check:
    h1, h2 = len(ctx.home.soup.find_all("h1")), len(ctx.home.soup.find_all("h2"))
    count_he = lambda n, one, many: "אף " + one if n == 0 else one + " אחת" if n == 1 else f"{n} {many}"  # noqa: E731
    return _check("headings", "pass" if h1 == 1 and h2 >= 2 else "warn",
                  (f"{h1} main heading(s) and {h2} section heading(s) on the homepage.",
                   f"בדף הבית: {count_he(h1, 'כותרת ראשית', 'כותרות ראשיות')} (H1) "
                   f"{'ו-' if h2 > 1 else 'ו'}{count_he(h2, 'כותרת משנה', 'כותרות משנה')} (H2)."),
                  ("Headings help AI tools understand what each part of the page is about.",
                   "כותרות עוזרות לכלי AI להבין על מה כל חלק בעמוד."),
                  ("Use one main heading saying what you do and where, then a heading for each section "
                   "(services, prices, location).",
                   "השתמשו בכותרת ראשית אחת שאומרת מה אתם עושים ואיפה, ואחריה כותרת לכל חלק (שירותים, מחירים, מיקום)."))


def check_https(ctx: Context) -> Check:
    url = ctx.home.url if ctx.home else ""
    if not url:
        ssl = "SSL" in ctx.snap.home_error or "security certificate" in ctx.snap.home_error
        if ssl:
            return _check("https", "fail", ("The site's security certificate (SSL) doesn't work.",
                                            "תעודת האבטחה (SSL) של האתר לא עובדת."),
                          ("Browsers and AI crawlers refuse or warn about sites with broken certificates.",
                           "דפדפנים וסורקי AI מסרבים להיכנס לאתרים עם תעודה שבורה, או מזהירים מפניהם."),
                          ("Renew or fix the SSL certificate. Most hosts and website builders offer it free.",
                           "חדשו או תקנו את תעודת ה-SSL. רוב חברות האחסון ומערכות האתרים נותנות אותה בחינם."))
        return _check("https", "unknown", ("We couldn't load the site, so we couldn't check HTTPS.",
                                           "לא הצלחנו לטעון את האתר, ולכן לא בדקנו HTTPS."))
    https = urlsplit(url).scheme == "https"
    return _check("https", "pass" if https else "fail",
                  ("The site loads over HTTPS.", "האתר נטען ב-HTTPS.") if https
                  else ("The site loads over plain HTTP.", "האתר נטען ב-HTTP רגיל, לא מאובטח."),
                  ("Search engines and AI tools prefer secure sites, and browsers warn visitors about insecure ones.",
                   "מנועי חיפוש וכלי AI מעדיפים אתרים מאובטחים, ודפדפנים מזהירים מבקרים מפני אתרים לא מאובטחים."),
                  ("Turn on HTTPS (an SSL certificate). Most hosts and website builders offer it free.",
                   "הפעילו HTTPS (תעודת SSL). רוב חברות האחסון ומערכות האתרים נותנות אותה בחינם."))


def check_sitemap(ctx: Context) -> Check:
    sm = ctx.snap.sitemap
    why = ("A sitemap lists every page so crawlers don't miss any.",
           "מפת אתר מפרטת את כל העמודים, כדי שסורקים לא יפספסו אף אחד.")
    fix = "Turn on the sitemap feature in your website builder or SEO plugin, and add it to Google Search Console."
    fix_he = "הפעילו את מפת האתר במערכת האתר או בתוסף ה-SEO, והוסיפו אותה ל-Google Search Console."
    declared_bad = [t for t in sm.tried if t["url"] in sm.declared and t["problem"]]
    if sm.ok and not declared_bad:
        return _check("sitemap", "pass", (f"Sitemap found: {sm.url} ({sm.loc_count} entries).",
                                          f"נמצאה מפת אתר: {sm.url} ({sm.loc_count} כתובות)."))
    problems = [f"{t['url']} {t['problem']}" for t in sm.tried if t["problem"]]
    problems_he = [f"{t['url']} {he_phrase(t['problem'])}" for t in sm.tried if t["problem"]]
    if sm.ok:
        return _check("sitemap", "warn",
                      (f"Your robots.txt points to a sitemap that has a problem ({'; '.join(problems[:2])}). "
                       f"{sm.url} works.",
                       f"קובץ robots.txt מפנה למפת אתר שיש בה בעיה ({'; '.join(problems_he[:2])}). {sm.url} עובדת."),
                      why, ("Update the 'Sitemap:' line in robots.txt to the sitemap that works.",
                            "עדכנו את השורה 'Sitemap:' בקובץ robots.txt למפת האתר שעובדת."))
    if not sm.tried:
        return _check("sitemap", "unknown", ("We couldn't check for a sitemap.", "לא הצלחנו לבדוק אם יש מפת אתר."))
    site = ctx.home.url if ctx.home else ctx.snap.requested_url
    # Didn't load, or the server refused us (a firewall's 401/403/429): we can't say there is no sitemap.
    if problems and all(("doesn't load" in t["problem"] or t["status"] in (401, 403, 429))
                        and host_of(t["url"]) == host_of(site) for t in sm.tried):
        return _check("sitemap", "unknown", ("We couldn't load your sitemap: " + "; ".join(problems[:2]) + ".",
                                             "לא הצלחנו לטעון את מפת האתר: " + "; ".join(problems_he[:2]) + "."))
    if any(t["status"] == 200 or t["url"] in sm.declared for t in sm.tried):
        found = ("No working sitemap found: " + "; ".join(problems[:3]) + ".",
                 "לא נמצאה מפת אתר תקינה: " + "; ".join(problems_he[:3]) + ".")
    else:
        found = ("No sitemap found.", "לא נמצאה מפת אתר.")
    return _check("sitemap", "warn", found, why,
                  (fix + (" Make sure it lists pages on this domain." if sm.other_hosts else ""),
                   fix_he + (" ודאו שהיא מפרטת עמודים בדומיין הזה." if sm.other_hosts else "")))


def check_mobile(ctx: Context) -> Check:
    viewport = ctx.home.soup.find("meta", attrs={"name": re.compile("^viewport$", re.I)})
    return _check("mobile", "pass" if viewport else "warn",
                  ("Mobile viewport setting found.", "נמצאה הגדרת תצוגה לנייד (viewport).") if viewport
                  else ("No mobile viewport setting found.", "לא נמצאה הגדרת תצוגה לנייד (viewport)."),
                  ("Most local searches happen on phones, and search tools favor mobile-friendly pages.",
                   "רוב החיפושים המקומיים נעשים בטלפון, וכלי חיפוש מעדיפים עמודים שמותאמים לנייד."),
                  ("Use a mobile-friendly (responsive) theme or template.",
                   "השתמשו בתבנית או בעיצוב שמותאמים לנייד (רספונסיביים)."))


def check_links(ctx: Context) -> Check:
    broken = ctx.snap.broken_links
    if broken:
        items = [f"'{b.label}' ({b.url}) {b.problem}" if b.label else f"{b.url} {b.problem}" for b in broken]
        items_he = [f"'{b.label}' ({b.url}) {he_phrase(b.problem)}" if b.label else f"{b.url} {he_phrase(b.problem)}"
                    for b in broken]
        return _check("links", "warn", ("Broken: " + "; ".join(items[:4]) + ".",
                                        "קישורים שבורים: " + "; ".join(items_he[:4]) + "."),
                      ("Crawlers follow your menu to learn about you. A link to a missing page is a dead end, and "
                       "the page it should lead to (often About or Reviews) never gets read.",
                       "סורקים עוברים על התפריט כדי להכיר אתכם. קישור לעמוד שלא קיים הוא מבוי סתום, והעמוד שהוא "
                       "אמור להוביל אליו (הרבה פעמים 'אודות' או 'ביקורות') אף פעם לא נקרא."),
                      ("Fix or remove these links in your site menu.", "תקנו או הסירו את הקישורים האלה בתפריט האתר."))
    if not ctx.snap.links_followed:
        return _check("links", "info", ("We didn't follow any links from the homepage.",
                                        "לא עברנו על קישורים מדף הבית."))
    return _check("links", "pass", (f"All {ctx.snap.links_followed} links we followed work.",
                                    f"כל {ctx.snap.links_followed} הקישורים שבדקנו עובדים."))


def check_llms(ctx: Context) -> Check:
    return _check("llms", "info",
                  ("llms.txt found.", "נמצא קובץ llms.txt.") if ctx.snap.llms_found
                  else ("No llms.txt file.", "אין קובץ llms.txt."),
                  fix=("An experimental standard. There's no clear evidence yet that AI tools use it, so it's optional.",
                       "תקן ניסיוני. עדיין אין הוכחה ברורה שכלי AI משתמשים בו, ולכן הוא לא חובה."))


@dataclass(frozen=True)
class CheckSpec:
    id: str
    func: Callable[[Context], Check]
    needs_content: bool = True     # needs readable pages; otherwise 'unknown' when we couldn't read the site


CHECKS = [
    CheckSpec("crawlers", check_crawlers, needs_content=False),
    CheckSpec("training", check_training, needs_content=False),
    CheckSpec("crawler_view", check_crawler_view, needs_content=False),
    CheckSpec("content", check_content, needs_content=False),
    CheckSpec("schema", check_schema),
    CheckSpec("name_in_text", check_name_in_text),
    CheckSpec("phone", check_phone),
    CheckSpec("phone_consistency", check_phone_consistency),
    CheckSpec("address", check_address),
    CheckSpec("hours", check_hours),
    CheckSpec("services", check_services),
    CheckSpec("prices", check_prices),
    CheckSpec("faq", check_faq),
    CheckSpec("reviews", check_reviews),
    CheckSpec("meta", check_meta),
    CheckSpec("headings", check_headings),
    CheckSpec("https", check_https, needs_content=False),
    CheckSpec("sitemap", check_sitemap, needs_content=False),
    CheckSpec("mobile", check_mobile),
    CheckSpec("links", check_links),
    CheckSpec("llms", check_llms, needs_content=False),
]


def run_checks(snapshot: SiteSnapshot, checks: list[CheckSpec] | None = None,
               weights: dict | None = None, ctx: Context | None = None, profile=None) -> list[Check]:
    """Pure: run every check on the snapshot. `profile` (an id or Profile; default: ctx.profile, which
    is 'general' unless set) sets the weights and the checks that barely apply; `weights` overrides both."""
    ctx = ctx or build_context(snapshot)
    if profile is not None:
        ctx.profile = get_profile(profile)
        ctx.cache.clear()
    prof = ctx.profile
    weights = {**WEIGHTS, **prof.weights, **(weights or {})}
    readable = ctx.home is not None and (ctx.problem is None or ctx.problem["kind"] == "placeholder")
    out = []
    for spec in checks or CHECKS:
        if spec.needs_content and not readable:
            reason = ctx.problem["message"] if ctx.problem else "We couldn't read the site."
            reason_he = ctx.problem.get("message_he") or he_phrase(reason) if ctx.problem else "לא הצלחנו לקרוא את האתר."
            c = _check(spec.id, "unknown", (f"Not checked: {reason}", f"לא נבדק: {reason_he}"))
        else:
            c = spec.func(ctx)
        c.base_status = c.status
        if c.id in prof.less and c.status in POINTS:
            c.status = "info"
            c.profile_note = f"Matters less for {prof.noun}, so it isn't scored."
        c.weight = 0 if c.status == "info" else weights.get(c.id, 0)
        out.append(c)
    return out


def choose_profile(ctx: Context, requested: str | None = None) -> None:
    """Set ctx.profile: the one asked for with --type, else the detected one (see detect_profile)."""
    if requested:
        ctx.profile, ctx.profile_source = get_profile(requested), "chosen"
        ctx.profile_reason = f"Chosen with --type {requested}."
    elif ctx.home is None or (ctx.problem and ctx.problem["kind"] != "placeholder"):
        ctx.profile, ctx.profile_source = PROFILES["general"], "default"
        ctx.profile_reason = "We couldn't read the site, so we used the general profile."
    else:
        pid, reason = detect_profile(ctx)
        ctx.profile = PROFILES[pid]
        ctx.profile_source = "detected" if pid != "general" else "default"
        ctx.profile_reason = reason
    ctx.cache.clear()


POINTS = {"pass": 1.0, "warn": 0.5, "fail": 0.0}


def score(checks: list[Check]) -> int | None:
    """0-100 from the weighted pass/warn/fail checks. 'unknown' and 'info' don't count. None if nothing counted."""
    scored = [c for c in checks if c.weight and c.status in POINTS]
    total = sum(c.weight for c in scored)
    return round(100 * sum(POINTS[c.status] * c.weight for c in scored) / total) if total else None


def build_schema_snippet(ctx: Context) -> str:
    """Schema.org JSON-LD for the business (the profile's type), pre-filled with what we detected."""
    return F.business_jsonld(extract_facts(ctx))


# ------------------------------------------------------- facts for the fixes

# Words that pick a more specific schema.org type within a profile, first match wins.
SCHEMA_TYPE_WORDS = [
    ("clinic", r"dental|dentist|שיניים|דנטל|אורתודונט", "Dentist"),
    ("clinic", r"beauty salon|מכון יופי|קוסמטי", "BeautySalon"),
    ("clinic", r"hair salon|מספרה", "HairSalon"),
    ("clinic", r"physiotherap|פיזיותרפ", "Physiotherapy"),
    ("clinic", r"veterinar|וטרינר", "VeterinaryCare"),
    ("restaurant", r"bakery|מאפי|קונדיטור", "Bakery"),
    ("restaurant", r"\bcafe\b|café|coffee shop|בית קפה|בית הקפה", "CafeOrCoffeeShop"),
    ("professional_service", r"lawyer|attorney|law firm|עורך דין|עורכת דין|עורכי דין|עו[\"״]ד", "LegalService"),
    ("professional_service", r"accountant|accounting|\bcpa\b|רואה חשבון|רואי חשבון|רו[\"״]ח", "AccountingService"),
    ("professional_service", r"insurance|ביטוח", "InsuranceAgency"),
    ("professional_service", r"notary|נוטריון", "Notary"),
    ("home_service", r"plumb|אינסטלט", "Plumber"),
    ("home_service", r"electrician|חשמלאי", "Electrician"),
    ("home_service", r"locksmith|מנעולן", "Locksmith"),
    ("home_service", r"roofing|roofer|איטום גגות", "RoofingContractor"),
    ("home_service", r"hvac|air condition|מיזוג|מזגנ", "HVACBusiness"),
    ("home_service", r"moving company|movers|הובלות", "MovingCompany"),
    ("home_service", r"renovat|remodel|general contractor|שיפוצ|קבלן", "GeneralContractor"),
]
DEFAULT_SCHEMA_TYPE = {"general": "LocalBusiness", "local_shop": "Store", "restaurant": "Restaurant",
                       "clinic": "MedicalClinic", "professional_service": "ProfessionalService",
                       "home_service": "HomeAndConstructionBusiness", "b2b": "Organization"}
GENERIC_BIZ_TYPES = {"LocalBusiness", "HomeAndConstructionBusiness", "ProfessionalService", "MedicalBusiness",
                     "HealthAndBeautyBusiness", "FoodEstablishment", "FinancialService"}


def choose_schema_type(ctx: Context) -> str:
    """The schema.org type for the snippet: a specific type the site already uses for this profile,
    else one picked from the site's words (Dentist, Bakery, LegalService, Plumber ...), else the
    profile's default (Organization for B2B: schema.org has no 'Manufacturer' type)."""
    pid = ctx.profile.id
    used = sorted(t for t in ctx.schema.types if t in SCHEMA_PROFILES.get(pid, set()) and t not in GENERIC_BIZ_TYPES)
    if used:
        return used[0]
    text = prominent_text(ctx) + " " + ctx.all_text[:5000]
    for p, rx, typ in SCHEMA_TYPE_WORDS:
        if p == pid and re.search(rx, text, re.I):
            return typ
    return DEFAULT_SCHEMA_TYPE.get(pid, "LocalBusiness")


def _category(ctx: Context, lang: str, names: list[str]) -> str:
    """What the business is, from the homepage title ('Name | Office supplies and binders'), if it says."""
    name_seg = title_name_segment(ctx.home)
    segs = [s.strip() for s in TITLE_SPLIT_RE.split(ctx.home.title) if s.strip() and s.strip() != name_seg]
    for s in segs:
        right_script = bool(HEB_LETTER_RE.search(s)) == (lang == "he")
        if (right_script and len(s.split()) <= 6 and not GENERIC_NAME_RE.match(s) and not find_cities(s)
                and not any(squash(n) and squash(n) in squash(s) for n in names)):
            return s
    return ""


def _address_facts(ctx: Context, merged: dict) -> dict:
    addr = merged.get("address")
    addr = addr[0] if isinstance(addr, list) and addr else addr
    if isinstance(addr, dict):
        return {k: str(addr.get(src) or "").strip() for k, src in (
            ("street", "streetAddress"), ("city", "addressLocality"), ("postal_code", "postalCode"),
            ("country", "addressCountry"))}
    m = STREET_RE.search(ctx.all_text)
    if not m:
        return {}
    around = ctx.all_text[m.start(): m.end() + 40]
    city = (find_cities(around) or [""])[-1]
    text = m.group().strip()
    street_word = re.search(r"(?:רחוב|רח['׳.]|שדרות|שד['׳.]|דרך)\s", text)
    if street_word and street_word.start() > 0:      # "...אביב רחוב הרצל 10" -> "רחוב הרצל 10"
        text = text[street_word.start():]
    if re.match(r"קיבוץ|מושב", text):
        return {"city": text, "address_text": text}
    return {"street": re.sub(rf",?\s*{re.escape(city)}$", "", text).strip(" ,") if city else text,
            "city": city, "address_text": text}


def extract_facts(ctx: Context) -> F.BusinessFacts:
    """What we know about the business, for the ready-to-paste fixes."""
    def make():
        lang = site_language(ctx)
        names = real_names(ctx)
        other = "en" if lang == "he" else "he"
        primary = names.get(lang) or names.get(other)
        guess = guess_business_name(ctx.home).strip() if ctx.home else ""
        # A title that is just the web address ('pacificcrestplumbing.com', a placeholder's) is not a name.
        name = primary[0] if primary else ("" if is_web_address(ctx, guess) else guess)
        alt = names[other][0] if other in names and names[other][0] != name else ""
        items, merged = business_items(ctx)
        hits = collect_phone_hits(ctx)
        counts: dict[str, int] = {}
        for h in hits:
            if h.channel in ("call", "text", "schema") and not h.problem:
                counts[h.key] = counts.get(h.key, 0) + 1
        main = max(counts, key=counts.get) if counts else ""
        wa = next((h for h in hits if h.channel == "whatsapp" and not h.problem), None)
        main_hit = next((h for h in hits if h.key == main), None) or wa
        emails = [unquote(str(a["href"])[7:]).split("?")[0] for p in ctx.pages for a in p.soup.find_all("a", href=True)
                  if str(a["href"]).lower().startswith("mailto:")] + EMAIL_RE.findall(ctx.all_text)
        home = ctx.home
        logo = merged.get("logo")
        logo = logo.get("url", "") if isinstance(logo, dict) else logo if isinstance(logo, str) else ""
        if not logo and home is not None:
            img = next((i for i in home.soup.find_all("img") if is_logo(i) and i.get("src")), None)
            logo = urljoin(home.url, str(img["src"])) if img else ""
        same_as = [str(x) for x in (merged.get("sameAs") if isinstance(merged.get("sameAs"), list) else [])]
        same_as += [str(a["href"]).split("?")[0] for a in (home.soup.find_all("a", href=True) if home else [])
                    if SOCIAL_RE.search(str(a["href"])) and not re.search(r"share|intent|/plugins/", str(a["href"]))]
        brands = []
        for u in site_links(ctx):
            m = re.search(r"/(?:brands?|מותגים)/([^/]+)/?$", unquote(urlsplit(u).path), re.I)
            if m:
                slug = m.group(1)
                brands.append(slug if HEB_LETTER_RE.search(slug) else slug.upper() if len(slug) <= 3
                              else slug.replace("-", " ").title())
        hours = merged.get("openingHours")
        addr = _address_facts(ctx, merged)
        key_main = main or (wa.key if wa else "")
        country = addr.get("country") or ("IL" if lang == "he" or re.match(r"0|\*|1(?:599|700|800)", key_main)
                                          else "US" if key_main.startswith("+1") else "")
        description = meta_content(home) if home else ""
        for raw, _ in find_phone_spans(description):     # suggest the main number, not a conflicting one
            if main_hit and normalize_phone(raw)[0] not in ("", main_hit.key):
                description = description.replace(raw, main_hit.display)
        labels = link_labels(ctx)
        key_pages = [(labels.get(url_key(p.url)) or re.split(r"\s+[|\-–—]\s+", p.title)[0] or p.url, p.url)
                     for p in ctx.pages[1:]]
        menu = next((u for u in site_links(ctx) if re.search(r"menu|תפריט", unquote(urlsplit(u).path), re.I)), "")
        return F.BusinessFacts(
            lang=lang, profile=ctx.profile.id, schema_type=choose_schema_type(ctx), name=name, alt_name=alt,
            url=home.url if home else ctx.snap.requested_url,
            phone=main_hit.display if main_hit else "", phone_intl=intl_phone(main_hit.key) if main_hit else "",
            whatsapp=f"https://wa.me/{re.sub(r'[^0-9]', '', intl_phone(wa.key))}" if wa else "",
            email=next(iter(dict.fromkeys(emails)), ""), street=addr.get("street", ""), city=addr.get("city", ""),
            postal_code=addr.get("postal_code", ""), country=country, address_text=addr.get("address_text", ""),
            hours_seen=find_hours(ctx.all_text) or "",
            opening_hours=hours if isinstance(hours, list) else [hours] if isinstance(hours, str) else [],
            logo=logo, image=meta_content(home, prop="og:image") if home else "",
            same_as=list(dict.fromkeys(same_as)), title=home.title if home else "", description=description,
            category=_category(ctx, lang, [n for n, _ in names.values()]) if home else "",
            area_served=service_area_towns(ctx.all_text) or _schema_area(merged), brands=list(dict.fromkeys(brands)),
            menu_url=menu, key_pages=key_pages, faq=collect_faq(ctx))
    return _cached(ctx, "facts", make)


# ------------------------------------------- business facts (website, AI check)

# Product and service words a small business uses in its menu, headings and title:
# (Hebrew pattern, English pattern, Hebrew label, English label as a modifier: "binder manufacturer").
PRODUCT_TERMS = [
    (r"קלסר(?:ים)?", r"binders?", "קלסרים", "binder"),
    (r"ציוד\s+ה?משרד(?:י)?", r"office\s+(?:supplies|products|equipment)", "ציוד משרדי", "office supplies"),
    (r"מחבר(?:ת|ות)|דפדפ(?:ת|ות)", r"notebooks?|notepads?", "מחברות", "notebook"),
    (r"נייר(?:ות)?", r"paper", "נייר", "paper"),
    (r"מכשירי\s+ה?כתיבה|עטים|טושים", r"writing\s+(?:instruments|supplies)|pens", "מכשירי כתיבה", "writing supplies"),
    (r"קרטון|אריזות", r"packaging|cardboard", "אריזות", "packaging"),
    (r"הובי|ציוד\s+ל?יצירה|ציוד\s+ל?אומנות", r"arts?\s+(?:and|&)\s+crafts|craft\s+supplies", "ציוד יצירה",
     "arts and crafts"),
    (r"ציוד\s+ל?בית\s+ה?ספר", r"school\s+supplies", "ציוד לבית הספר", "school supplies"),
    (r"הנהלת\s+חשבונות", r"bookkeeping", "הנהלת חשבונות", "bookkeeping"),
    (r"דפוס|בית\s+דפוס", r"printing", "דפוס", "printing"),
    (r"דלת(?:ות)?", r"doors?", "דלתות", "door"),
    (r"חלונ(?:ות)?|חלון", r"windows?", "חלונות", "window"),
    (r"מטבח(?:ים)?", r"kitchens?", "מטבחים", "kitchen"),
    (r"רהיט(?:ים)?|ריהוט", r"furniture", "רהיטים", "furniture"),
    (r"ריצוף|אריחים|קרמיקה", r"tiles?|flooring", "ריצוף", "flooring"),
    (r"גופי\s+תאורה|תאורה", r"lighting|lamps?", "תאורה", "lighting"),
    (r"אלומיניום", r"alumin(?:i)?um", "אלומיניום", "aluminium"),
    (r"מזרנ(?:ים)?|מזרן", r"mattress(?:es)?", "מזרנים", "mattress"),
    (r"פרגול(?:ה|ות)", r"pergolas?", "פרגולות", "pergola"),
    (r"וילונות|וילון", r"curtains?|blinds", "וילונות", "curtain"),
    (r"בגדי(?:ם)?|אופנה|הלבשה", r"clothing|clothes|fashion|apparel", "בגדים", "clothing"),
    (r"נעליים|נעלי", r"shoes?|footwear", "נעליים", "shoe"),
    (r"תכשיט(?:ים)?", r"jewel(?:le)?ry", "תכשיטים", "jewellery"),
    (r"צעצוע(?:ים)?", r"toys?", "צעצועים", "toy"),
    (r"פרח(?:ים)?", r"flowers?", "פרחים", "flower"),
    (r"אופניים", r"bicycles?|bikes?", "אופניים", "bicycle"),
    (r"מחשב(?:ים)?", r"computers?|laptops?", "מחשבים", "computer"),
    (r"סלולר|טלפונים\s+ניידים", r"(?:mobile|cell)\s*phones?|smartphones?", "טלפונים ניידים", "mobile phone"),
    (r"מוצרי\s+חשמל", r"appliances|electronics", "מוצרי חשמל", "electronics"),
    (r"קוסמטיקה|מוצרי\s+טיפוח", r"cosmetics|skin\s*care", "קוסמטיקה", "cosmetics"),
    (r"חיות\s+מחמד", r"pet\s+(?:food|supplies)", "מוצרים לחיות מחמד", "pet supplies"),
    (r"דגים|דג\s+טרי", r"fish", "דגים", "fish"),
    (r"פירות\s+ים|מאכלי\s+ים", r"seafood|sea\s+food", "פירות ים", "seafood"),
    (r"יינות|יין", r"wines?", "יינות", "wine"),
    (r"משקפיים|משקפי|עדשות\s+מגע", r"glasses|eyewear|contact\s+lenses", "משקפיים", "eyewear"),
    (r"צמיג(?:ים)?", r"tires|tyres", "צמיגים", "tyre"),
    (r"חלקי\s+חילוף", r"(?:spare|auto)\s+parts", "חלקי חילוף", "spare parts"),
    (r"צמח(?:ים)?|משתלה", r"plants|plant\s+nursery", "צמחים", "plant"),
    (r"עוג(?:ה|ות)", r"cakes?", "עוגות", "cake"),
    (r"פיצ(?:ה|ות)", r"pizzas?", "פיצה", "pizza"),
    (r"סושי", r"sushi", "סושי", "sushi"),
    (r"המבורגר(?:ים)?", r"burgers?", "המבורגרים", "burger"),
    (r"חומוס", r"hummus", "חומוס", "hummus"),
    (r"גלידה|גלידות", r"ice\s*cream|gelato", "גלידה", "ice cream"),
    (r"קייטרינג", r"catering", "קייטרינג", "catering"),
    (r"צילום|צלם", r"photograph(?:y|er)", "צילום", "photography"),
    (r"בניית\s+אתרים|עיצוב\s+אתרים", r"web\s*(?:design|development)", "בניית אתרים", "web design"),
    (r"שיווק\s+דיגיטלי|קידום\s+אתרים", r"digital\s+marketing|seo", "שיווק דיגיטלי", "digital marketing"),
    (r"ניקיון|ניקוי", r"cleaning", "ניקיון", "cleaning"),
    (r"הובל(?:ה|ות)", r"moving|removals", "הובלות", "moving"),
    (r"גינון|גננות", r"gardening|landscaping", "גינון", "gardening"),
    (r"שיפוצ(?:ים)?", r"renovations?|remodel(?:l)?ing", "שיפוצים", "renovation"),
    (r"מיזוג\s+(?:אוויר|אויר)|מזגנ(?:ים)?", r"air\s+condition(?:ing|ers?)|hvac", "מיזוג אוויר", "air conditioning"),
    (r"אינסטלציה", r"plumbing", "אינסטלציה", "plumbing"),
    (r"עבודות\s+חשמל", r"electrical\s+work", "עבודות חשמל", "electrical"),
    (r"הדברה", r"pest\s+control", "הדברה", "pest control"),
    (r"(?:אנרגיה|מערכות|פאנלים)\s+סולארי(?:ת|ות|ים)", r"solar", "אנרגיה סולארית", "solar energy"),
    (r"ביטוח(?:ים)?", r"insurance", "ביטוח", "insurance"),
    (r"נדל[\"״]?ן", r"real\s+estate", "נדל\"ן", "real estate"),
    (r"השתלות\s+שיניים|שתלים", r"dental\s+implants?", "השתלות שיניים", "dental implant"),
    (r"יישור\s+שיניים", r"orthodontics|braces", "יישור שיניים", "orthodontics"),
    (r"הסרת\s+שיער", r"hair\s+removal", "הסרת שיער", "hair removal"),
    (r"ציפורניים|מניקור|פדיקור", r"nails|manicure|pedicure", "ציפורניים", "nail"),
    (r"פיזיותרפיה", r"physiotherapy|physical\s+therapy", "פיזיותרפיה", "physiotherapy"),
    (r"יוגה", r"yoga", "יוגה", "yoga"),
    (r"פילאטיס", r"pilates", "פילאטיס", "pilates"),
    (r"שיעורי\s+נהיגה|לימוד\s+נהיגה", r"driving\s+(?:lessons|school)", "שיעורי נהיגה", "driving lesson"),
    (r"שיעורים\s+פרטיים|שיעורי\s+עזר", r"tutoring", "שיעורים פרטיים", "tutoring"),
]
_TERM_RES = [(re.compile(rf"{NOT_HEB_BEFORE}[והבלמשכ]{{0,2}}(?:{he}){NOT_HEB_AFTER}"),
              re.compile(rf"(?<![\w-])(?:{en})(?![\w-])", re.I), he_label, en_label)
             for he, en, he_label, en_label in PRODUCT_TERMS]
# The kind of B2B business, from words anywhere on the site, first match wins.
B2B_ROLES = [(r"יצרן|יצרנ|מפעל|ייצור|מייצר|manufactur|factory", "יצרן", "manufacturer"),
             (r"יבואן|יבואנ|יבוא|import", "יבואן", "importer"),
             (r"סיטונא|wholesal", "סיטונאי", "wholesaler"),
             (r"מפיץ|מפיצ|הפצה|distribut", "מפיץ", "distributor")]
# How a category reads per profile with product words: Hebrew "{role} {terms}", English "{terms} {role}".
CATEGORY_TEMPLATES = {"local_shop": ("חנות {t}", "{t} shop"), "restaurant": ("מסעדת {t}", "{t} restaurant"),
                      "clinic": ("מרפאה ל{t}", "{t} clinic"), "home_service": ("שירותי {t}", "{t} services"),
                      "professional_service": ("שירותי {t}", "{t} services"), "general": ("עסק ל{t}", "{t} business")}


# Drinks: a restaurant's wine list doesn't make it a 'wine restaurant' when it names any food too.
DRINK_TERMS = {"wine"}


def product_terms(ctx: Context, limit: int = 2) -> list[tuple[str, str]]:
    """The product or service words the site leads with, most frequent first: [(Hebrew, English)].
    Counted in the homepage title (x3), menu links (x2), headings and the homepage description (x1).
    For a restaurant, drink words (wine) only count when no food word is found."""
    texts: list[tuple[str, int]] = []
    if ctx.home is not None:
        name_seg = title_name_segment(ctx.home)
        texts += [(s, 3) for s in TITLE_SPLIT_RE.split(ctx.home.title) if s.strip() and s.strip() != name_seg]
        texts.append((meta_content(ctx.home), 1))
    texts += [(label, 2) for label in link_labels(ctx).values() if len(label.split()) <= 5]
    for p in ctx.pages:
        for h in p.soup.find_all(["h1", "h2", "h3"]):
            t = h.get_text(" ", strip=True)
            if t and "?" not in t and len(t.split()) <= 8:
                texts.append((t, 1))
    counts: Counter = Counter()
    for text, weight in texts:
        for he_rx, en_rx, he, en in _TERM_RES:
            if he_rx.search(text) or en_rx.search(text):
                counts[(he, en)] += weight
    if ctx.profile.id == "restaurant" and any(en not in DRINK_TERMS for _, en in counts):
        for term in [t for t in counts if t[1] in DRINK_TERMS]:
            del counts[term]
    return [term for term, _ in counts.most_common(limit)]


def _join(terms: list[str], lang: str) -> str:
    if lang == "he":
        return " ו".join(terms)
    return " and ".join(terms)


def business_category(ctx: Context) -> tuple[str, str]:
    """(Hebrew, English) words for what the business is, specific enough to ask an AI assistant
    for a recommendation: the profile plus the site's main product or service words
    ('יצרן קלסרים וציוד משרדי' / 'binder and office supplies manufacturer'). Falls back to the
    specific schema.org type (Dentist, Plumber ...), then a generic word for the profile."""
    pid = ctx.profile.id
    terms = product_terms(ctx)
    he_terms, en_terms = [t[0] for t in terms], [t[1] for t in terms]
    stype = choose_schema_type(ctx)
    specific = stype != DEFAULT_SCHEMA_TYPE.get(pid) and stype not in GENERIC_BIZ_TYPES and stype in F.CATEGORY
    if pid == "b2b":
        text = prominent_text(ctx) + " " + ctx.all_text[:20000]
        role = next(((he, en) for rx, he, en in B2B_ROLES if re.search(rx, text, re.I)), ("ספק", "supplier"))
        if terms:
            return f"{role[0]} {_join(he_terms, 'he')}", f"{_join(en_terms, 'en')} {role[1]}"
        return role
    if specific:
        return F.CATEGORY[stype]
    if terms:
        he_t, en_t = CATEGORY_TEMPLATES.get(pid, CATEGORY_TEMPLATES["general"])
        return he_t.format(t=_join(he_terms, "he")), en_t.format(t=_join(en_terms, "en"))
    if pid != "general":
        return F.CATEGORY.get(DEFAULT_SCHEMA_TYPE.get(pid, ""), ("", ""))
    names = [n for n, _ in business_names(ctx).values()]
    title_cat = _category(ctx, site_language(ctx), names) if ctx.home is not None else ""
    return (title_cat, "") if site_language(ctx) == "he" else ("", title_cat)


def business_summary(ctx: Context) -> dict:
    """The business facts the website shows and the AI check asks about."""
    site_url = ctx.home.url if ctx.home else ctx.snap.requested_url
    out = {"name": "", "name_he": "", "name_en": "", "aliases": [], "domain": host_of(site_url) or site_url,
           "category_he": "", "category_en": "", "city": "", "city_he": "", "city_en": "", "country": "", "phone": "",
           "email": "",
           "profile": ctx.profile.id, "products_he": [], "products_en": []}
    if ctx.home is None or (ctx.problem and ctx.problem["kind"] != "placeholder"):
        return out
    facts = extract_facts(ctx)
    names = real_names(ctx)
    he_cat, en_cat = business_category(ctx)
    terms = product_terms(ctx)
    # A bare web-address label ('classerica') isn't shown as a name, but the AI check matches it as an alias.
    aliases = [n for n in [facts.alt_name, *(n for n, _ in business_names(ctx).values())] if n and n != facts.name]
    out.update(name=facts.name, name_he=names.get("he", ("", ""))[0], name_en=names.get("en", ("", ""))[0],
               aliases=list(dict.fromkeys(aliases))[:5], category_he=he_cat, category_en=en_cat,
               city=facts.city, city_he=city_names(facts.city)[0], city_en=city_names(facts.city)[1],
               country=facts.country, phone=facts.phone, email=facts.email,
               products_he=[t[0] for t in terms], products_en=[t[1] for t in terms])
    return out


def suggest_robots(ctx: Context) -> F.RobotsSuggestion:
    """robots.txt that lets the AI search crawlers read the homepage and the key pages we scanned."""
    sitemap = ctx.snap.sitemap.url if ctx.snap.sitemap.ok else ""
    if ctx.robots_state == "server_error":
        text = "User-agent: *\nAllow: /\n" + (f"\nSitemap: {sitemap}\n" if sitemap else "")
        return F.RobotsSuggestion(text, ["A simple file that loads, instead of the server error."],
                                  list(SEARCH_CRAWLERS))
    existing = ctx.snap.robots.text if ctx.robots_state == "ok" else ""
    paths = [urlsplit(p.url).path or "/" for p in ctx.pages[1:]]
    return F.merge_robots(existing, list(SEARCH_CRAWLERS), paths, robots_allows, sitemap, list(TRAINING_CRAWLERS))


# On a placeholder ('Launching Soon') homepage only these fixes still apply: they're about the domain and
# hosting and will matter after launch. Advice on the page's content (schema, hours, phone, titles ...)
# would describe the placeholder, not the business, so it's left out; 'publish_site' lists it instead.
PLACEHOLDER_FIXES = {"publish_site", "crawlers", "noindex", "crawler_view", "https"}


def build_fixes(ctx: Context, checks: list[Check], platform: F.Platform) -> list[F.Fix]:
    """One fix per non-passing scored check (plus optional extras), with a ready-to-paste snippet where
    we can write one, ranked by impact x ease. Impact = the score points the fix is worth. A placeholder
    homepage gets 'publish_site' first and only the fixes in PLACEHOLDER_FIXES after it."""
    placeholder = bool(ctx.problem) and ctx.problem["kind"] == "placeholder"
    facts = extract_facts(ctx)
    lang = facts.lang
    total = sum(c.weight for c in checks if c.weight and c.status in POINTS) or 1
    where = lambda kind: F.where_to_put(platform, kind)  # noqa: E731
    code = {"snippet_lang": "code"}
    fixes = []
    for c in checks:
        if not c.weight or c.status not in ("fail", "warn"):
            continue
        fid, kw = c.id, {"where_to_put": where("content")}
        if c.id == "crawlers":
            if "noindex" in c.found or "not to list it" in c.found:
                fid, kw = "noindex", {"where_to_put": where("noindex")}
            else:
                rs = suggest_robots(ctx)
                kw = {"where_to_put": where("robots")}
                if rs.unblocked:
                    kw.update(code, snippet=rs.text, snippet_type="robots.txt",
                              how=F.FIX_TEXT["crawlers"][1][2] + " What changes: " + " ".join(rs.changes)
                              + " Training crawlers (GPTBot, ClaudeBot, Google-Extended, CCBot ...) are left as "
                                "they are: whether AI companies may train on your site is your choice.")
        elif c.id == "crawler_view":
            kw = {"where_to_put": where("firewall")}
        elif c.id == "content" and placeholder:
            fid = "publish_site"
        elif c.id == "content":
            kw["effort"] = "medium" if c.status == "warn" else "hard"
        elif c.id == "schema":
            kw.update(code, snippet=F.business_jsonld(facts), snippet_type="json-ld", where_to_put=where("jsonld"))
            if facts.schema_type == "Organization":
                kw["how"] = (F.FIX_TEXT["schema"][1][2] + " schema.org has no separate 'Manufacturer' type: "
                             "Organization with your brands and a sales contact is the standard way to describe one."
                             + (" Check the spelling of the brand names (we read them from your brand page "
                                "addresses)." if facts.brands else ""))
        elif c.id == "name_in_text":
            web = business_names(ctx).get("en")
            named = facts      # the English name is only in the web address: a blank to fill, not 'Papira'
            if lang == "he" and not facts.alt_name and web and web[1] == BARE_LABEL:
                named = replace(facts, alt_name=F.fill("השם באנגלית", "English name", lang))
            kw.update(snippet=F.name_text(named), snippet_type="text", snippet_lang=lang)
        elif c.id == "phone_consistency":
            fid = "phone_malformed" if c.status == "fail" else fid
            kw["where_to_put"] = where("buttons")
        elif c.id == "services" and ctx.profile.products_count_as_services:
            fid = "products"
        elif c.id == "faq":
            if "couldn't read its questions" in c.found:
                fid = "faq_unreadable"
            else:
                kw.update(snippet=F.faq_suggestions_text(ctx.profile.id, lang), snippet_type="text",
                          snippet_lang=lang, where_to_put=where("faq"))
        elif c.id == "meta":
            kw.update(snippet=F.title_meta_text(facts), snippet_type="meta", snippet_lang=lang,
                      where_to_put=where("meta"))
        elif c.id in ("https", "sitemap", "mobile", "links", "headings", "reviews", "prices"):
            kw["where_to_put"] = ""
        impact = 100 * c.weight * (1 - POINTS[c.status]) / total
        fixes.append(F.make_fix(fid, c.id, impact, c.status, **kw))
    faq = next((c for c in checks if c.id == "faq"), None)
    pairs = collect_faq(ctx)
    if faq and faq.status == "pass" and "FAQPage" not in ctx.schema.types and len(pairs) >= 2:
        fixes.append(F.make_fix("faq_schema", "faq", 100 * faq.weight * 0.25 / total, "optional", **code,
                                snippet=F.faq_jsonld(pairs), snippet_type="json-ld", where_to_put=where("jsonld")))
    if ctx.snap.llms_found is False and ctx.home is not None and not ctx.problem:
        fixes.append(F.make_fix("llms", "llms", 0, "optional", snippet=F.llms_txt(facts), snippet_type="llms.txt",
                                snippet_lang=lang, where_to_put=where("llms")))
    if placeholder:
        ranked = F.rank_fixes([f for f in fixes if f.id in PLACEHOLDER_FIXES])
        return sorted(ranked, key=lambda f: f.id != "publish_site")       # stable: the rest keep their order
    return F.rank_fixes(fixes)


# -------------------------------------------------------------------------- audit

def _view_summary(v: CrawlerView, normal: Page | None) -> dict:
    verdict, sentence = describe_view(v, normal)
    p = v.page
    return {"bot": v.bot, "purpose": v.purpose, "user_agent": v.ua, "status": v.status, "error": v.error,
            "title": p.title if p else "", "words": p.words if p else None, "verdict": verdict, "summary": sentence}


def audit(url: str, session=None, now: dt.datetime | None = None, max_pages: int = DEFAULT_MAX_PAGES,
          profile: str | None = None) -> AuditResult:
    """Crawl the site and run every check. `profile` is a PROFILES id; None detects it from the site.
    Raises AuditError only for an unusable URL or profile; sites that block us, time out or have SSL
    errors still get a result that explains what happened."""
    if profile is not None:
        get_profile(profile)
    snap = crawl(url, max_pages=max_pages, session=session)
    return audit_from_snapshot(snap, profile=profile, now=now)


def audit_from_snapshot(snap: SiteSnapshot, *, profile: str | None = None,
                        now: dt.datetime | None = None) -> AuditResult:
    """Run the checks, the business-type profile, the score and the fixes on a site crawl() already
    downloaded. Pure: no network. The website crawls once and hands the snapshot to every module."""
    if profile is not None:
        get_profile(profile)
    ctx = build_context(snap)
    choose_profile(ctx, profile)
    checks = run_checks(snap, ctx=ctx)
    site_url = snap.home.url if snap.home else snap.requested_url
    result = AuditResult(url=site_url, domain=host_of(site_url) or site_url,
                         scanned_at=(now or dt.datetime.now()).strftime("%B %d, %Y"))
    result.pages = [{"url": p.url, "status": p.status, "seconds": round(p.elapsed, 2), "words": p.words,
                     "fetched_as": p.fetched_as} for p in snap.pages]
    result.crawlers = ctx.crawler_access
    result.crawler_views = [_view_summary(v, snap.normal_home) for v in snap.crawler_views]
    result.problems = [{"url": i.url, "problem": i.problem, "status": i.status, "source": i.source, "label": i.label}
                       for i in snap.broken_links + snap.fetch_errors]
    result.problem = ctx.problem
    result.audited_as = snap.audited_as
    result.notes = list(snap.notes)
    result.notes_he = [he_phrase(n) for n in snap.notes]
    result.profile = {"id": ctx.profile.id, "label": ctx.profile.label, "source": ctx.profile_source,
                      "reason": ctx.profile_reason}
    result.language = site_language(ctx)
    pages = ctx.pages or ([snap.home] if snap.home else [])
    platform = F.detect_platform([(p.html, p.headers) for p in pages])
    result.platform = platform.__dict__.copy()
    result.fixes = build_fixes(ctx, checks, platform)
    by_check = {c.id: c for c in checks}
    for fx in result.fixes:      # the check's own section in the report shows the same snippet
        c = by_check.get(fx.check_id)
        if c is not None and fx.snippet and c.status in ("fail", "warn"):
            c.snippet = fx.snippet
    result.checks = checks
    # A site AI crawlers can't read (bot wall, block page, no answer) gets no score: the few checks we could
    # run (robots.txt, HTTPS) would give it a misleading 45-50. Nor does a "coming soon" placeholder: 41 for a
    # 'Launching Soon' page reads as decent. ctx.problem explains what happened.
    result.score = score(checks) if ctx.home is not None and ctx.problem is None else None
    result.business = business_summary(ctx)
    return result


# ------------------------------------------------------------------------- output

STATUS_WORDS = {"pass": "Found", "warn": "Partly there", "fail": "Missing", "info": "For information",
                "unknown": "Couldn't check"}
STATUS_RANK = {"fail": 0, "warn": 1, "pass": 2}


def to_fix(result: AuditResult) -> list[Check]:
    """Non-passing checks, most important first (missing before partly there, then by weight)."""
    return sorted([c for c in result.checks if c.weight and c.status in ("fail", "warn")],
                  key=lambda c: (STATUS_RANK[c.status], -c.weight))


def _counts(result: AuditResult) -> tuple[list[Check], int]:
    scored = [c for c in result.checks if c.weight and c.status in POINTS]
    return scored, sum(c.status == "pass" for c in scored)


def report_text(result: AuditResult, tty: bool = False) -> str:
    style = (lambda code, s: f"\033[{code}m{s}\033[0m") if tty else (lambda code, s: s)
    marks = {"pass": style("32", "✔"), "warn": style("33", "!"), "fail": style("31", "✘"), "unknown": "?"}
    wrap = lambda label, s: textwrap.fill(s, 88, initial_indent=f"    {label}", subsequent_indent=" " * (4 + len(label)))
    scored, found = _counts(result)
    placeholder = bool(result.problem) and result.problem["kind"] == "placeholder"
    score_txt = (f"Score: {result.score}/100" if result.score is not None
                 else "No score (the site isn't live yet)" if placeholder else "No score (we couldn't read the site)")
    lines = [f"\nGEO audit: {result.domain}  ({len(result.pages)} pages scanned, {result.scanned_at})"]
    if result.problem:
        lines.append(style("1", "Problem: ") + result.problem["message"])
    for n in result.notes:
        lines.append(wrap("Note: ", n))
    if result.profile:
        lines.append(wrap("Type: ", f"{result.profile['label']}. {result.profile['reason']}"
                                    + (f" Platform: {result.platform['name']}." if result.platform else "")))
    by_check = {c.id: c for c in result.checks}
    top = [f for f in result.fixes if f.impact > 0][:5]
    if top:
        lines.append("\n" + style("1", "Fix these first") + "  (ready-to-paste fixes are in the HTML report)")
        for i, f in enumerate(top, 1):
            c = by_check.get(f.check_id)
            lines.append(f" {i:>2}. {marks.get(c.status, '!') if c else '!'} {f.title}  [{f.effort}, "
                         f"+{max(1, round(f.impact))} points]")
            if c and f.status in ("fail", "warn"):
                lines.append(wrap("Found: ", c.found))
            lines.append(wrap("Fix:   ", f.how))
    lines.append("\n" + style("1", f"AI assistants can clearly find {found} of {len(scored)} things they look for. "
                                    f"{score_txt}\n"))
    shown = {f.check_id for f in top}
    todo = [c for c in to_fix(result) if c.id not in shown]
    if todo:
        lines.append(style("1", "Also worth fixing" if top else "Fix these first"))
        for i, c in enumerate(todo, 1):
            lines.append(f" {i:>2}. {marks[c.status]} {c.title}")
            lines.append(wrap("Found: ", c.found))
            lines.append(wrap("Fix:   ", c.fix))
        lines.append("")
    lines.append(style("1", "Already working"))
    lines += [f"  {marks['pass']} {c.title}: {c.found}" for c in scored if c.status == "pass"]
    less = [c for c in result.checks if c.profile_note]
    if less:
        lines.append("\n" + style("1", "Matters less for this type of business (not scored)"))
        lines += [f"  - {c.title}: {c.found}" for c in less]
    unknown = [c for c in result.checks if c.status == "unknown"]
    if unknown:
        lines.append("\n" + style("1", "Couldn't check"))
        lines += [f"  ? {c.title}: {c.found}" for c in unknown]
    if result.problems:
        lines.append("\n" + style("1", "Pages we couldn't check"))
        lines += [f"  - {p['url']}: {p['problem']}" for p in result.problems]
    for c in result.checks:
        if c.status == "info" and not c.profile_note:
            lines.append(f"\n  i {c.title}: {c.found} {c.fix}")
    return "\n".join(lines) + "\n"


def print_report(result: AuditResult) -> None:
    out = sys.stdout
    text = report_text(result, tty=bool(getattr(out, "isatty", lambda: False)()))
    try:
        print(text)
    except UnicodeEncodeError:
        enc = getattr(out, "encoding", None) or "ascii"
        print(text.encode(enc, errors="replace").decode(enc, errors="replace"))


def typo(s: str) -> str:
    """Curly apostrophes and quotes for prose shown in the HTML report."""
    s = re.sub(r"(\w)'(\w)", "\\1\u2019\\2", s)
    s = re.sub(r"'([^']+)'", "\u2018\\1\u2019", s)
    return re.sub(r'"([^"]+)"', "\u201c\\1\u201d", s)


HEBREW_RUN = re.compile(r"([\u0590-\u05FF][\u0590-\u05FF\s'׳״|.,:\-–]*[\u0590-\u05FF])")


def e(s) -> str:
    """Escape for HTML (quotes too) and wrap Hebrew fragments in <bdi> so they read correctly in English text."""
    return HEBREW_RUN.sub(r"<bdi>\1</bdi>", html.escape(typo(str(s)), quote=True))


SNIPPET_LABELS = {"robots.txt": "Suggested robots.txt (the whole file)", "json-ld": "Code to paste (JSON-LD)",
                  "meta": "Suggested title and description", "text": "Text to use", "llms.txt": "Draft llms.txt"}


def _first_sentence(s: str) -> str:
    m = re.match(r"(.+?[.!?])(?:\s|$)", s or "")
    return m.group(1) if m else (s or "")


def _effort_tag(f) -> str:
    return f'<span class="tag effort">{e(f.effort.capitalize())}</span>'


def _points_tag(f) -> str:
    return f'<span class="tag pts">+{max(1, round(f.impact))} points</span>' if f.impact > 0 else ""


def _snippet_html(sid: str, snippet: str, kind: str, lang: str) -> str:
    """A <pre> block with a copy button. Code stays left-to-right; Hebrew text reads right-to-left,
    each line taking its own direction (so URLs and English words in it stay in order)."""
    if not snippet:
        return ""
    rtl = lang == "he"
    attrs = ' dir="rtl" lang="he" class="snippet text rtl"' if rtl else (
        ' dir="ltr" class="snippet code"' if lang in ("code", "") else ' dir="ltr" class="snippet text"')
    fill_note = ('<p class="small">Replace every “[FILL IN: …]” before you paste it.</p>'
                 if "[FILL IN:" in snippet or "FILL IN" in snippet else "")
    return (f'<div class="snip"><div class="snip-head"><span>{e(SNIPPET_LABELS.get(kind, "Ready to paste"))}</span>'
            f'<button type="button" class="copy" data-target="{sid}">Copy</button></div>{fill_note}'
            f'<pre{attrs}><code id="{sid}">{html.escape(snippet)}</code></pre></div>')


COPY_JS = """<script>
document.addEventListener("click", function (ev) {
  var b = ev.target.closest ? ev.target.closest("button.copy") : null;
  if (!b) return;
  var el = document.getElementById(b.getAttribute("data-target"));
  if (!el) return;
  function done(ok) {
    b.textContent = ok ? "Copied" : "Press Ctrl+C";
    setTimeout(function () { b.textContent = "Copy"; }, 1600);
  }
  function fallback() {
    var r = document.createRange(); r.selectNodeContents(el);
    var s = window.getSelection(); s.removeAllRanges(); s.addRange(r);
    var ok = false;
    try { ok = document.execCommand("copy"); } catch (err) { ok = false; }
    done(ok);
  }
  if (navigator.clipboard && window.isSecureContext) {
    navigator.clipboard.writeText(el.textContent).then(function () { done(true); }, fallback);
  } else { fallback(); }
});
</script>"""


def render_html(result: AuditResult) -> str:
    scored, found = _counts(result)
    counts = {s: sum(c.status == s for c in scored) for s in ("pass", "warn", "fail")}
    bar_order = sorted(scored, key=lambda c: (-STATUS_RANK[c.status], -c.weight))
    segments = "".join(
        f'<span class="seg {c.status}" style="flex-grow:{c.weight}" title="{e(c.title)}: {STATUS_WORDS[c.status]}"></span>'
        for c in bar_order)
    score_txt = f"Score {result.score} out of 100" if result.score is not None else "No score"

    by_check = {c.id: c for c in result.checks}
    top = [f for f in result.fixes if f.impact > 0][:5]
    top_html = "".join(f"""
      <li>
        <div class="fix-head"><h3>{e(f.title)}</h3><span class="tags">{_effort_tag(f)}{_points_tag(f)}</span></div>
        <p>{e(f.why)}</p>
        <p><strong>How:</strong> {e(_first_sentence(f.how))} <a href="#fix-{f.id}">{'See the ready-to-paste fix'
                                                                               if f.snippet else 'Details'} ↓</a></p>
      </li>""" for f in top)

    fixes, covered = [], set()
    for i, f in enumerate(result.fixes):
        c = by_check.get(f.check_id)
        covered.add(f.check_id)
        tag = (f'<span class="tag {c.status}">{STATUS_WORDS[c.status]}</span>' if c and f.status in ("fail", "warn")
               else '<span class="tag optional">Optional</span>')
        found = f'<p class="seen">{e(c.found)}</p>' if c and f.status in ("fail", "warn") else ""
        where = f'<p class="where"><strong>Where to put it ({e(result.platform.get("name") or "your site")}):</strong> ' \
                f'{e(f.where_to_put)}</p>' if f.where_to_put else ""
        fixes.append(f"""
      <li id="fix-{f.id}">
        <div class="fix-head"><h3>{e(f.title)}</h3><span class="tags">{tag}{_effort_tag(f)}{_points_tag(f)}</span></div>
        {found}
        <p><strong>Why it matters.</strong> {e(f.why)}</p>
        <p><strong>What to do.</strong> {e(f.how)}</p>{_snippet_html(f"snip-{i}", f.snippet, f.snippet_type, f.snippet_lang)}
        {where}
      </li>""")
    for c in to_fix(result):          # checks without a generated fix (e.g. results built by hand)
        if c.id in covered:
            continue
        fixes.append(f"""
      <li>
        <div class="fix-head"><h3>{e(c.title)}</h3><span class="tag {c.status}">{STATUS_WORDS[c.status]}</span></div>
        <p class="seen">{e(c.found)}</p>
        <p><strong>Why it matters.</strong> {e(c.why)}</p>
        <p><strong>What to do.</strong> {e(c.fix)}</p>{_snippet_html(f"snip-c-{c.id}", c.snippet, "", "code")}
      </li>""")

    working = "".join(f"<li><strong>{e(c.title)}.</strong> <span class=\"muted\">{e(c.found)}</span></li>"
                      for c in scored if c.status == "pass")
    unknown = "".join(f"<li><strong>{e(c.title)}.</strong> <span class=\"muted\">{e(c.found)}</span></li>"
                      for c in result.checks if c.status == "unknown")
    less = "".join(f"<li><strong>{e(c.title)}.</strong> <span class=\"muted\">{e(c.found)}</span></li>"
                   for c in result.checks if c.status == "info" and c.profile_note)
    info = "".join(f"<p><strong>{e(c.title)}.</strong> {e(c.found)} {e(c.fix)}</p>"
                   for c in result.checks if c.status == "info" and not c.profile_note)
    prof = result.profile or {}
    noun = PROFILES[prof["id"]].noun if prof.get("id") in PROFILES else "this kind of business"
    plat = result.platform.get("name") if result.platform and result.platform.get("id") != "custom" else ""
    profile_line = (f'<p class="profile"><strong>Checked as: {e(prof.get("label", ""))}.</strong> '
                    f'{e(prof.get("reason", ""))}{f" Website platform: {e(plat)}." if plat else ""} '
                    f'<span class="muted">Not the right type? Run the audit again with <code>--type</code> and one of: '
                    f'{", ".join(PROFILES)}.</span></p>' if prof else "")
    access_word = {True: ("ok", "Allowed"), False: ("no", "Blocked"), None: ("", "Unknown")}
    crawler_rows = "".join(
        f"<tr><td>{e(c['bot'])}</td><td>{e(c['purpose'])}</td>"
        f"<td class=\"{access_word[c['allowed']][0]}\">{access_word[c['allowed']][1]}"
        f"{(' (' + e(c['note']) + ')') if c.get('note') else ''}</td></tr>"
        for c in result.crawlers)
    view_rows = "".join(
        f"<tr><td>{e(v['bot'])}</td><td>{e(v['status'] if v['status'] is not None else '-')}</td>"
        f"<td>{e(v['words'] if v['words'] is not None else '-')}</td><td>{e(v['summary'])}</td></tr>"
        for v in result.crawler_views)
    page_rows = "".join(f"<li><a href=\"{html.escape(p['url'], quote=True)}\">{html.escape(p['url'])}</a> "
                        f"<span class=\"muted\">{p['words']} words</span></li>" for p in result.pages)
    problem_rows = "".join(f"<li>{html.escape(p['url'])} <span class=\"muted\">{e(p['problem'])}</span></li>"
                           for p in result.problems)
    lead = ("Your site isn’t live yet." if result.problem and result.problem["kind"] == "placeholder"
            else "We couldn’t check everything.")
    banner = (f'<div class="banner"><strong>{lead}</strong> {e(result.problem["message"])}</div>'
              if result.problem else "")
    notes = "".join(f'<p class="note">{e(n)}</p>' for n in result.notes)
    title = (f"AI assistants can clearly find {found} of {len(scored)} things they look for on your website."
             if scored else "We couldn’t read your website, so we couldn’t check what AI assistants find.")

    return f"""<!doctype html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1, viewport-fit=cover">
<title>AI visibility report for {html.escape(result.domain)}</title>
<link rel="preconnect" href="https://fonts.googleapis.com">
<link rel="preconnect" href="https://fonts.gstatic.com" crossorigin>
<link href="https://fonts.googleapis.com/css2?family=Atkinson+Hyperlegible:wght@400;700&display=swap" rel="stylesheet">
<style>
  :root {{
    --bg: #EEF2F3; --surface: #FFFFFF; --ink: #18232E; --muted: #56636F; --line: #D3DCE1;
    --found: #1F7A5A; --partial: #B7791F; --missing: #B5432F;
    --found-soft: #E2F0EA; --partial-soft: #F7ECD9; --missing-soft: #F6E2DE; --partial-ink: #85560F;
    color-scheme: light;
  }}
  @media (prefers-color-scheme: dark) {{
    :root {{
      --bg: #0F161C; --surface: #172129; --ink: #E5ECEF; --muted: #9BA9B4; --line: #2B3843;
      --found: #52C49C; --partial: #E3AC50; --missing: #F07D66;
      --found-soft: #17332A; --partial-soft: #352A16; --missing-soft: #3A201B; --partial-ink: #E3AC50;
      color-scheme: dark;
    }}
  }}
  * {{ box-sizing: border-box; }}
  body {{ margin: 0; background: var(--bg); color: var(--ink);
    font: 17px/1.55 "Atkinson Hyperlegible", system-ui, -apple-system, "Segoe UI", Roboto, sans-serif;
    padding: env(safe-area-inset-top, 0px) 0 env(safe-area-inset-bottom, 0px); }}
  main {{ max-width: 44rem; margin: 0 auto; padding: 2.5rem 1.25rem 4rem; }}
  a {{ color: inherit; }}
  .site {{ display: flex; flex-wrap: wrap; justify-content: space-between; gap: .25rem 1rem; color: var(--muted); font-size: .95rem; }}
  h1 {{ font-size: clamp(1.75rem, 5.5vw, 2.5rem); line-height: 1.15; letter-spacing: -0.01em;
    margin: 1.25rem 0 1.75rem; max-width: 20ch; }}
  .banner {{ background: var(--missing-soft); border: 2px solid var(--missing); border-radius: 10px;
    padding: .9rem 1.1rem; margin: 0 0 1.5rem; }}
  .note {{ color: var(--muted); font-size: .95rem; margin: 0 0 .75rem; }}
  .meter {{ display: flex; gap: 4px; height: 36px; }}
  .seg {{ border-radius: 4px; min-width: 8px; }}
  .seg.pass {{ background: var(--found); }}
  .seg.warn {{ background: repeating-linear-gradient(135deg, var(--partial) 0 6px, var(--partial-soft) 6px 10px);
    box-shadow: inset 0 0 0 2px var(--partial); }}
  .seg.fail {{ background: var(--missing-soft); box-shadow: inset 0 0 0 2px var(--missing); }}
  .legend {{ display: flex; flex-wrap: wrap; gap: .5rem 1.25rem; margin-top: .9rem; font-size: .95rem; }}
  .legend span {{ display: inline-flex; align-items: center; gap: .45rem; }}
  .legend i {{ width: 14px; height: 14px; border-radius: 3px; display: inline-block; }}
  .legend .score {{ margin-left: auto; color: var(--muted); }}
  h2 {{ font-size: 1.35rem; margin: 3rem 0 .75rem; }}
  ol.fixes {{ padding-left: 1.6rem; margin: 0; }}
  ol.fixes > li {{ background: var(--surface); border: 1px solid var(--line); border-radius: 10px;
    padding: 1.1rem 1.25rem; margin-bottom: .9rem; }}
  ol.fixes > li::marker {{ font-weight: 700; color: var(--muted); }}
  .fix-head {{ display: flex; flex-wrap: wrap; align-items: baseline; justify-content: space-between; gap: .4rem 1rem; }}
  h3 {{ font-size: 1.08rem; margin: 0; }}
  .tag {{ font-size: .85rem; font-weight: 700; padding: .1rem .6rem; border-radius: 999px; white-space: nowrap; }}
  .tag.fail {{ background: var(--missing-soft); color: var(--missing); }}
  .tag.warn {{ background: var(--partial-soft); color: var(--partial-ink); }}
  .seen {{ color: var(--muted); margin: .35rem 0 .75rem; }}
  ol.fixes p {{ margin: .4rem 0; }}
  ul.working {{ list-style: none; padding: 0; margin: 0; }}
  ul.working li {{ padding: .55rem 0 .55rem 1.9rem; border-top: 1px solid var(--line); position: relative; }}
  ul.working li::before {{ content: "✓"; position: absolute; left: .3rem; color: var(--found); font-weight: 700; }}
  ul.working.unknown li::before {{ content: "?"; color: var(--muted); }}
  .muted, .small {{ color: var(--muted); }}
  .small {{ font-size: .9rem; }}
  details {{ margin-top: .75rem; }}
  summary {{ cursor: pointer; font-weight: 700; }}
  summary:focus-visible, a:focus-visible {{ outline: 3px solid var(--found); outline-offset: 2px; border-radius: 4px; }}
  pre {{ background: var(--bg); border: 1px solid var(--line); border-radius: 8px; padding: .9rem;
    overflow-x: auto; font-size: .8rem; line-height: 1.45; }}
  .table-wrap {{ overflow-x: auto; }}
  table {{ border-collapse: collapse; width: 100%; font-size: .93rem; margin: .5rem 0 1.25rem; }}
  th, td {{ text-align: left; padding: .45rem .6rem; border-bottom: 1px solid var(--line); vertical-align: top; }}
  td.ok {{ color: var(--found); font-weight: 700; }}
  td.no {{ color: var(--missing); font-weight: 700; }}
  .tech {{ background: var(--surface); border: 1px solid var(--line); border-radius: 10px; padding: 1rem 1.25rem; margin-top: 3rem; }}
  .tech ul {{ padding-left: 1.2rem; word-break: break-all; }}
  footer {{ margin-top: 2.5rem; color: var(--muted); font-size: .92rem; }}
  .profile {{ background: var(--surface); border: 1px solid var(--line); border-radius: 10px; padding: .8rem 1.1rem;
    margin: 0 0 1rem; }}
  code {{ font-family: ui-monospace, SFMono-Regular, Consolas, monospace; font-size: .9em; }}
  ol.top {{ padding-left: 1.6rem; margin: 0; }}
  ol.top > li {{ background: var(--surface); border: 2px solid var(--found); border-radius: 10px;
    padding: 1rem 1.25rem; margin-bottom: .9rem; }}
  ol.top p {{ margin: .4rem 0; }}
  .tags {{ display: inline-flex; flex-wrap: wrap; gap: .35rem; }}
  .tag.effort, .tag.optional {{ background: var(--bg); color: var(--muted); }}
  .tag.pts {{ background: var(--found-soft); color: var(--found); }}
  .snip {{ margin-top: .75rem; }}
  .snip-head {{ display: flex; justify-content: space-between; align-items: center; gap: 1rem; font-weight: 700;
    font-size: .92rem; }}
  button.copy {{ font: inherit; font-size: .85rem; padding: .25rem .8rem; border-radius: 6px; cursor: pointer;
    border: 1px solid var(--line); background: var(--surface); color: var(--ink); }}
  button.copy:focus-visible {{ outline: 3px solid var(--found); outline-offset: 2px; }}
  pre.snippet {{ white-space: pre-wrap; word-break: break-word; margin: .4rem 0 0; }}
  pre.snippet.code {{ white-space: pre; direction: ltr; text-align: left; }}
  pre.snippet.rtl {{ direction: rtl; text-align: right; unicode-bidi: plaintext; }}
  pre.snippet.rtl code {{ unicode-bidi: plaintext; }}
  .where {{ font-size: .95rem; }}
  ul.working.less li::before {{ content: "–"; color: var(--muted); }}
</style>
</head>
<body>
<main>
  <div class="site"><span>{html.escape(result.domain)}</span><span>Checked {html.escape(result.scanned_at)}</span></div>
  <h1>How ready {html.escape(result.domain)} is for AI assistants</h1>
  {banner}{notes}
  {profile_line}

  {'<h2>Fix these first</h2><ol class="top">' + top_html + '</ol>' if top_html else '<h2>Nothing urgent to fix</h2>'}

  <h2>Your score</h2>
  <p class="lead">{title}</p>
  <div class="meter" role="img" aria-label="{found} found, {counts['warn']} partly there, {counts['fail']} missing. Wider blocks matter more.">{segments}</div>
  <div class="legend">
    <span><i class="seg pass"></i>{counts['pass']} found</span>
    <span><i class="seg warn"></i>{counts['warn']} partly there</span>
    <span><i class="seg fail"></i>{counts['fail']} missing</span>
    <span class="score">{score_txt}</span>
  </div>

  {'<h2>Everything to fix, with ready-to-paste fixes</h2><ol class="fixes">' + ''.join(fixes) + '</ol>' if fixes else ''}

  <h2>Already working</h2>
  <ul class="working">{working or '<li>Nothing yet. Start with the first fix above.</li>'}</ul>
  {f'<h2>Matters less for {e(noun)}</h2><p class="muted">Reported, but not counted in the score.</p><ul class="working less">' + less + '</ul>' if less else ''}
  {'<h2>Couldn’t check</h2><ul class="working unknown">' + unknown + '</ul>' if unknown else ''}
  {'<h2>Pages we couldn’t check</h2><ul class="working unknown">' + problem_rows + '</ul>' if problem_rows else ''}

  <details class="tech">
    <summary>Technical details</summary>
    <h3 style="margin-top:1rem">AI crawler access (robots.txt)</h3>
    <div class="table-wrap"><table>
      <thead><tr><th>Crawler</th><th>Used for</th><th>Access</th></tr></thead>
      <tbody>{crawler_rows}</tbody>
    </table></div>
    <h3>What AI crawlers get (homepage)</h3>
    <div class="table-wrap"><table>
      <thead><tr><th>Simulated crawler</th><th>HTTP</th><th>Words</th><th>Result</th></tr></thead>
      <tbody>{view_rows or '<tr><td colspan="4">Not checked.</td></tr>'}</tbody>
    </table></div>
    {info}
    <h3>Pages scanned</h3>
    <ul>{page_rows or '<li>None.</li>'}</ul>
  </details>

  <footer>This report checks your website. It doesn’t yet check what AI assistants actually say about your business.</footer>
</main>
{COPY_JS}
</body>
</html>
"""


def result_to_json(result: AuditResult) -> dict:
    d = {k: v for k, v in result.__dict__.items() if k not in ("checks", "fixes")}
    d["checks"] = [dict(c.__dict__) for c in result.checks]
    d["fixes"] = [dict(f.__dict__) for f in result.fixes]
    return d


# --------------------------------------------------------------------------- main

def _positive_int(s: str) -> int:
    n = int(s)
    if n < 1:
        raise argparse.ArgumentTypeError("must be at least 1 (the homepage)")
    return n


def main(argv: list[str] | None = None, session=None) -> int:
    # Windows consoles (cp1252) can't print ✔ or Hebrew; never let printing stop the report.
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(encoding="utf-8", errors="replace")
        except (AttributeError, ValueError, OSError):
            pass
    ap = argparse.ArgumentParser(description="Check how ready a business website is for AI assistants (GEO).")
    ap.add_argument("url", help="the business website, e.g. https://example.com")
    ap.add_argument("--max-pages", type=_positive_int, default=DEFAULT_MAX_PAGES,
                    help=f"pages to scan, including the homepage (default {DEFAULT_MAX_PAGES})")
    ap.add_argument("--html", default="geo_report.html", help="where to save the HTML report ('' to skip)")
    ap.add_argument("--json", default="", help="also save the raw results as JSON")
    ap.add_argument("--type", choices=list(PROFILES), default=None, dest="profile",
                    help="the kind of business, which changes what matters (default: detected from the site)")
    args = ap.parse_args(argv)

    try:
        result = audit(args.url, session=session, max_pages=args.max_pages, profile=args.profile)
    except AuditError as exc:
        print(f"Can't audit: {exc}", file=sys.stderr)
        return 2
    saved = []
    if args.html:
        with open(args.html, "w", encoding="utf-8") as f:
            f.write(render_html(result))
        saved.append(f"HTML report saved to {args.html}")
    if args.json:
        with open(args.json, "w", encoding="utf-8") as f:
            json.dump(result_to_json(result), f, indent=2, ensure_ascii=False)
        saved.append(f"JSON results saved to {args.json}")
    print_report(result)
    for line in saved:
        print(line)
    return 0


if __name__ == "__main__":
    sys.exit(main())
