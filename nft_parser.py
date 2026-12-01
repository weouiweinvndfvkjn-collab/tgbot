"""Парсер страниц поиска NFT (выдача бота-поисковика) и фильтр по чёрному списку."""

from __future__ import annotations

import re
from dataclasses import dataclass

# Строка-пункт с NFT:
# • Myth Mask #77014 (https://t.me/nft/MythMask-77014) (burned)
BULLET_RE = re.compile(r"^\s*[•·●∙▪▫‣⁃\-*]\s+(?P<body>.+)$")
ITEM_RE = re.compile(
    r"^(?P<name>.+?)\s*#(?P<number>\d+)\s*"
    r"(?:\((?P<link>https?://t\.me/nft/[^)\s]+)\))?\s*(?P<rest>.*)$",
    re.IGNORECASE,
)
PAGE_MARKER_RE = re.compile(
    r"Результаты поиска|Владелец\s*[:：]|Модель\s*[:：]|Узор\s*[:：]",
    re.IGNORECASE,
)
OWNER_RE = re.compile(r"^\s*Владелец\s*[:\-]\s*(?P<value>.+?)\s*$", re.IGNORECASE)
BARE_NAME_RE = re.compile(r"^[A-Za-z][A-Za-z0-9 .'’&+\-]*$")
BURNED_RE = re.compile(r"\(\s*burned\s*\)|🔥", re.IGNORECASE)
USERNAME_RE = re.compile(r"^[A-Za-z0-9_]{3,32}$")
AT_RE = re.compile(r"@([A-Za-z0-9_]{3,32})")
TG_LINK_RE = re.compile(r"t\.me/([A-Za-z0-9_]{3,32})(?:[/?#]|$)", re.IGNORECASE)


@dataclass
class NftItem:
    """Один NFT из выдачи."""

    name: str
    number: str
    link: str
    owner: str | None = None
    burned: bool = False

    @property
    def key(self) -> str:
        """Уникальный ключ предмета (ссылка)."""
        return self.link.lower()

    @property
    def display(self) -> str:
        """Строка в том виде, в котором её ждёт пользователь."""
        line = f"• {self.name} #{self.number} ({self.link})"
        if self.owner:
            line += f" @{self.owner}"
        return line


@dataclass
class FilterStats:
    """Счётчики для отчёта «что скрыли»."""

    total: int = 0
    unique: int = 0
    duplicates: int = 0
    burned: int = 0
    no_owner: int = 0
    blacklisted: int = 0

    @property
    def kept(self) -> int:
        return self.unique - self.burned - self.no_owner - self.blacklisted


def _extract_username(value: str) -> str | None:
    """Достаёт username из значения строки «Владелец: ...»."""
    value = (value or "").strip()
    if not value:
        return None

    match = AT_RE.search(value)
    if match:
        return match.group(1)

    match = TG_LINK_RE.search(value)
    if match and match.group(1).lower() != "nft":
        return match.group(1)

    token = value.split()[0].strip("()[]<>,;")
    if USERNAME_RE.match(token):
        return token
    return None


def build_nft_link(name: str, number: str) -> str:
    """Собирает ссылку из названия и номера: Myth Mask #159665 → .../MythMask-159665."""
    slug = re.sub(r"[^0-9A-Za-z]", "", name or "")
    if not slug:
        return ""
    return f"https://t.me/nft/{slug}-{number}"


def parse_items(text: str) -> list[NftItem]:
    """Возвращает все NFT из текста (одна или несколько страниц подряд)."""
    items: list[NftItem] = []
    current: NftItem | None = None
    page_like = bool(PAGE_MARKER_RE.search(text or ""))

    for raw_line in (text or "").splitlines():
        line = raw_line.strip()
        if not line:
            continue

        body = line
        bullet = BULLET_RE.match(line)
        if bullet:
            body = bullet.group("body").strip()

        match = ITEM_RE.match(body)
        if match:
            name = match.group("name").strip()
            has_link = bool(match.group("link"))
            # Без ссылки и без «•» строку принимаем, только если это похоже
            # на чистое название подарка: «Myth Mask #159665».
            bare_item = bool(BARE_NAME_RE.match(name)) and len(name) <= 64
            if not (bullet or has_link or page_like or bare_item):
                match = None

        if match:
            number = match.group("number")
            link = (match.group("link") or "").strip() or build_nft_link(name, number)
            if not link:
                continue

            rest = match.group("rest") or ""
            if current is not None:
                items.append(current)
            current = NftItem(
                name=name,
                number=number,
                link=link,
                burned=bool(BURNED_RE.search(rest)),
            )

            # Владелец может быть и в той же строке: «#123 ... Владелец: @user»
            inline_owner = re.search(r"Владелец\s*[:\-]\s*(.+)$", rest, re.IGNORECASE)
            if inline_owner:
                current.owner = _extract_username(inline_owner.group(1))
            continue

        # Строки, не относящиеся ни к одному предмету, игнорируем.
        if current is None:
            continue

        if BURNED_RE.search(line):
            current.burned = True

        owner_match = OWNER_RE.match(line)
        if owner_match:
            current.owner = _extract_username(owner_match.group("value"))

            # «Владелец: Имя (@user)» — ссылка в тексте тоже подойдёт.
            if current.owner is None:
                link_match = TG_LINK_RE.search(owner_match.group("value"))
                if link_match and link_match.group(1).lower() != "nft":
                    current.owner = link_match.group(1)

    if current is not None:
        items.append(current)
    return items


def dedupe_items(items: list[NftItem]) -> list[NftItem]:
    """Убирает повторы по ссылке, предпочитая не-burned версию с владельцем."""
    unique: dict[str, NftItem] = {}
    for item in items:
        existing = unique.get(item.key)
        if existing is None:
            unique[item.key] = item
            continue
        if existing.burned and not item.burned:
            unique[item.key] = item
            existing = item
        if not existing.owner and item.owner:
            existing.owner = item.owner
        if item.burned is False:
            existing.burned = False
    return list(unique.values())


def filter_items(items: list[NftItem], blacklist: object) -> tuple[list[NftItem], FilterStats]:
    """Оставляет только не-burned предметы с владельцем вне чёрного списка."""
    stats = FilterStats(total=len(items))
    unique = dedupe_items(items)
    stats.unique = len(unique)
    stats.duplicates = stats.total - stats.unique

    kept: list[NftItem] = []
    for item in unique:
        if item.burned:
            stats.burned += 1
            continue
        if not item.owner:
            stats.no_owner += 1
            continue
        if item.owner in blacklist:  # type: ignore[operator]
            stats.blacklisted += 1
            continue
        kept.append(item)
    return kept, stats
