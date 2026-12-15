"""Interest tags: stable ids in the data and the API, localised labels for people.

The spot data, the planner, the MCP tools and the web form all use the ids
below. ``normalize`` also accepts any label (ja / zh / en, English case-
insensitive), so a chat model or a user can say 博物館, 博物馆 or Museum.
"""
from __future__ import annotations

LANGS = ("ja", "zh", "en")

TAGS: dict[str, dict[str, str]] = {
    "museum": {"ja": "博物館", "zh": "博物馆", "en": "Museum"},
    "history": {"ja": "歴史", "zh": "历史", "en": "History"},
    "indoor": {"ja": "屋内", "zh": "室内", "en": "Indoor"},
    "art": {"ja": "アート", "zh": "艺术", "en": "Art"},
    "art_museum": {"ja": "美術館", "zh": "美术馆", "en": "Art museum"},
    "nature": {"ja": "自然", "zh": "自然", "en": "Nature"},
    "stroll": {"ja": "散歩", "zh": "散步", "en": "Stroll"},
    "garden": {"ja": "庭園", "zh": "庭园", "en": "Garden"},
    "viewpoint": {"ja": "展望", "zh": "展望", "en": "Viewpoint"},
    "night_view": {"ja": "夜景", "zh": "夜景", "en": "Night view"},
    "landmark": {"ja": "ランドマーク", "zh": "地标", "en": "Landmark"},
    "experience": {"ja": "体験", "zh": "体验", "en": "Experience"},
    "food": {"ja": "グルメ", "zh": "美食", "en": "Food"},
    "market": {"ja": "市場", "zh": "市场", "en": "Market"},
    "shopping": {"ja": "買い物", "zh": "购物", "en": "Shopping"},
    "neighborhood": {"ja": "街歩き", "zh": "街区", "en": "Neighborhood"},
    "temple": {"ja": "寺", "zh": "寺庙", "en": "Temple"},
    "shrine": {"ja": "神社", "zh": "神社", "en": "Shrine"},
    "culture": {"ja": "文化", "zh": "文化", "en": "Culture"},
    "architecture": {"ja": "建築", "zh": "建筑", "en": "Architecture"},
    "park": {"ja": "公園", "zh": "公园", "en": "Park"},
    "aquarium": {"ja": "水族館", "zh": "水族馆", "en": "Aquarium"},
    "sightseeing": {"ja": "観光", "zh": "观光", "en": "Sightseeing"},
    "hiking": {"ja": "登山", "zh": "登山", "en": "Hiking"},
    "anime": {"ja": "アニメ", "zh": "动漫", "en": "Anime"},
    "electronics": {"ja": "電気", "zh": "电器", "en": "Electronics"},
    "souvenirs": {"ja": "お土産", "zh": "伴手礼", "en": "Souvenirs"},
    "breakfast": {"ja": "朝食", "zh": "早餐", "en": "Breakfast"},
    "picnic": {"ja": "ピクニック", "zh": "野餐", "en": "Picnic"},
}

_BY_LABEL: dict[str, str] = {}
for _id, _labels in TAGS.items():
    _BY_LABEL[_id] = _id
    for _lang in LANGS:
        _BY_LABEL.setdefault(_labels[_lang].casefold(), _id)


def normalize(tag: str) -> str | None:
    """Tag id for an id or any label, or None if it is not a known tag."""
    return _BY_LABEL.get(str(tag).strip().casefold())


def label(tag_id: str, lang: str) -> str:
    """The tag's label in ``lang`` (the id itself if unknown)."""
    return TAGS.get(tag_id, {}).get(lang, tag_id)
