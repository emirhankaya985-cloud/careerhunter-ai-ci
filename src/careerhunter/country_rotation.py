"""Hourly country focus and bounded discovery on verified public ATS boards.

A focus country is a search target, never evidence of actual source coverage.
Full board snapshots must be persisted before any country report filtering.
"""
from __future__ import annotations

import re
from datetime import datetime, timezone
from zoneinfo import ZoneInfo

# Practical research targets, not salary promises or a country quality ranking.
COUNTRIES = {
    'US': ('United States', 'USA', 'San Francisco', 'New York', 'Seattle', 'Austin', 'Boston'),
    'DE': ('Germany', 'Deutschland', 'Berlin', 'Munich', 'München', 'Hamburg'),
    'GB': ('United Kingdom', 'UK', 'London', 'Manchester'),
    'CA': ('Canada', 'Toronto', 'Vancouver', 'Montreal'),
    'CH': ('Switzerland', 'Zurich', 'Zürich', 'Geneva'),
    'NL': ('Netherlands', 'Amsterdam', 'Rotterdam'),
    'AU': ('Australia', 'Sydney', 'Melbourne'),
    'SE': ('Sweden', 'Stockholm', 'Gothenburg'),
    'DK': ('Denmark', 'Copenhagen'),
    'NO': ('Norway', 'Oslo'),
    'FI': ('Finland', 'Helsinki'),
    'IE': ('Ireland', 'Dublin'),
    'FR': ('France', 'Paris', 'Lyon'),
    'AT': ('Austria', 'Vienna', 'Wien'),
    'BE': ('Belgium', 'Brussels'),
    'LU': ('Luxembourg',),
    'SG': ('Singapore',),
    'JP': ('Japan', 'Tokyo', 'Osaka'),
    'KR': ('South Korea', 'Republic of Korea', 'Seoul'),
    'NZ': ('New Zealand', 'Auckland', 'Wellington'),
    'AE': ('United Arab Emirates', 'UAE', 'Dubai', 'Abu Dhabi'),
    'IL': ('Israel', 'Tel Aviv'),
    'TW': ('Taiwan', 'Taipei'),
    'CZ': ('Czech Republic', 'Czechia', 'Prague'),
    'PL': ('Poland', 'Warsaw', 'Krakow'),
    'EE': ('Estonia', 'Tallinn'),
    'LT': ('Lithuania', 'Vilnius'),
    'LV': ('Latvia', 'Riga'),
    'ES': ('Spain', 'Madrid', 'Barcelona'),
    'PT': ('Portugal', 'Lisbon', 'Porto'),
    'IT': ('Italy', 'Milan', 'Rome'),
    'IS': ('Iceland', 'Reykjavik'),
    'SI': ('Slovenia', 'Ljubljana'),
    'BG': ('Bulgaria', 'Sofia'),
    'HR': ('Croatia', 'Zagreb'),
    'CY': ('Cyprus', 'Nicosia'),
    'GR': ('Greece', 'Athens', 'Thessaloniki'),
    'HU': ('Hungary', 'Budapest'),
    'MT': ('Malta', 'Valletta'),
    'RO': ('Romania', 'Bucharest', 'Cluj-Napoca'),
    'SK': ('Slovakia', 'Bratislava'),
    'CN': ('China', 'PRC', 'People’s Republic of China', 'Beijing', 'Shanghai', 'Shenzhen', 'Hangzhou'),
    'SA': ('Saudi Arabia', 'Riyadh'),
    'QA': ('Qatar', 'Doha'),
    'TR': ('Türkiye', 'Turkey', 'Istanbul', 'İstanbul', 'Ankara'),
}
FIXED = ('US', 'DE', 'GB')
# All seven endpoints returned nonempty valid JSON on 2026-11-20.
# They are global boards; no country coverage is inferred from employer identity.
DISCOVERY_BOARDS = (
    ('Canonical', 'canonical'), ('Datadog', 'datadog'),
    ('Cloudflare', 'cloudflare'), ('Elastic', 'elastic'),
    ('MongoDB', 'mongodb'), ('Grafana Labs', 'grafanalabs'), ('Adyen', 'adyen'),
)


def hour_index(at: datetime) -> int:
    if at.tzinfo is None:
        raise ValueError('country rotation requires a timezone-aware datetime')
    return int(at.astimezone(timezone.utc).timestamp()) // 3600


def country_batch(at: datetime) -> tuple[str, ...]:
    rotating = tuple(code for code in COUNTRIES if code not in FIXED)
    size = 6 - len(FIXED)
    start = hour_index(at) * size % len(rotating)
    return FIXED + tuple(rotating[(start + i) % len(rotating)] for i in range(size))


def discovery_companies(at: datetime) -> list[dict]:
    # Bound extra work to two boards/hour; every board is revisited within 4h.
    start = hour_index(at) * 2 % len(DISCOVERY_BOARDS)
    return [dict(name=DISCOVERY_BOARDS[(start+i) % len(DISCOVERY_BOARDS)][0],
                 greenhouse=DISCOVERY_BOARDS[(start+i) % len(DISCOVERY_BOARDS)][1])
            for i in range(2)]


EU_COUNTRIES = frozenset({
    'AT', 'BE', 'BG', 'HR', 'CY', 'CZ', 'DK', 'EE', 'FI', 'FR', 'DE',
    'GR', 'HU', 'IE', 'IT', 'LV', 'LT', 'LU', 'MT', 'NL', 'PL', 'PT',
    'RO', 'SK', 'SI', 'ES', 'SE',
})
NORDIC_COUNTRIES = frozenset({'DK', 'FI', 'IS', 'NO', 'SE'})
EUROPE_REMOTE_COUNTRIES = EU_COUNTRIES | frozenset({'GB', 'CH', 'IS', 'NO'})


def location_countries(location: str) -> set[str]:
    text = location.casefold().replace('i\u0307', 'i')
    result = {code for code, aliases in COUNTRIES.items() if any(
        re.search(r'(?<!\w)' + re.escape(alias.casefold()) + r'(?!\w)', text)
        for alias in aliases)}

    # Explicit regional remote scopes describe eligible market regions, not
    # verified work authorization. Keep EMEA and bare "remote" unassigned.
    if re.search(r'(?<!\w)(?:eu|european union)(?!\w)', text):
        result.update(EU_COUNTRIES)
    if re.search(r'(?<!\w)(?:scandinavia)(?!\w)', text):
        result.update({'DK', 'NO', 'SE'})
    if re.search(r'(?<!\w)(?:nordics|nordic countries)(?!\w)', text):
        result.update(NORDIC_COUNTRIES)
    if re.search(r'(?<!\w)(?:remote\s*(?:[-–—:/]\s*|in\s+)?europe|europe remote|european remote)(?!\w)', text):
        result.update(EUROPE_REMOTE_COUNTRIES)
    return result


def rotation_report(jobs, at: datetime) -> str:
    batch = country_batch(at)
    stamp = at.astimezone(ZoneInfo('Europe/Istanbul')).strftime('%Y-%m-%d %H:%M')
    rotating_count = len(COUNTRIES) - len(FIXED)
    coverage_hours = (rotating_count + 2) // 3
    lines = [f'\n## Ülke odağı — {stamp} TRT',
             '\nABD, Almanya ve İngiltere sabit; diğer hedef ülkeler üçerli döner.',
             f'{len(COUNTRIES)} ülke ve açık bölgesel uzaktan çalışma kapsamı; '
             f'kesintisiz döngüde yaklaşık {coverage_hours} saatte hedeflenir.',
             'Bu süre kaynakların erişilebilir olduğu ideal döngüdür; '
             'GitHub Actions gecikmesi ve kaynak hataları ülke taramasını etkiler.',
             '\n| Ülke | Konumu eşleşen ilan | Profil puanı ≥65, kıdemli değil |',
             '|---|---:|---:|']
    for code in batch:
        found = [j for j in jobs if code in location_countries(j.location)]
        relevant = [j for j in found if (j.match_score or 0) >= 65
                    and j.experience_level != 'senior']
        lines.append(f'| {COUNTRIES[code][0]} | {len(found)} | {len(relevant)} |')
    lines += ['\nSıfır sonuç: bu koşumdaki kaynaklarda doğrulanmış ülke konumu yok; '
              'ülkenin iş piyasası tamamen tarandı anlamına gelmez.',
              'Açık EU, Avrupa ve Nordik bölge kapsamı ilgili hedeflere eşlenir; EMEA ve çıplak “remote” belirsiz kalır. '
              'Profil puanı; vize, sponsorluk, ücret veya başvuru uygunluğu kanıtı değildir.']
    return '\n'.join(lines) + '\n'
