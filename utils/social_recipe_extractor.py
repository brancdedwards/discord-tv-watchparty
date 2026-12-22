"""
Extract recipes from TikTok and Facebook captions.

Both sites put the caption in their public page HTML. Neither is an official
API, so every failure here ends in a saved link plus a hint, never an error.
"""
from __future__ import annotations

from html import unescape
import argparse
import json
import logging
import re
from urllib.parse import unquote, urlparse

from utils.recipe_site_extractor import FetchError, RecipeSiteExtraction, extract_recipe_site, fetch_page
from utils.youtube_recipe_extractor import detect_tags

logger = logging.getLogger(__name__)

SOCIAL_HOSTS = {
    "tiktok.com": "tiktok",
    "facebook.com": "facebook",
    "fb.watch": "facebook",
    "fb.com": "facebook",
}
SITE_NAMES = {"tiktok": "TikTok", "facebook": "Facebook"}
# Links in captions that never lead to a recipe page
IGNORED_LINK_HOSTS = (*SOCIAL_HOSTS, "instagram.com", "youtube.com", "youtu.be", "amazon.com", "amzn.to")
MAX_LINKS_TO_FOLLOW = 2

NUMBER = r"(?:\d|[¼½¾⅓⅔⅛⅜⅝⅞])"
UNIT = (
    r"(?:cups?|tbsps?|tablespoons?|tsps?|teaspoons?|oz|ounces?|lbs?|pounds?|g|gr|grams?|kg|ml|l|"
    r"cloves?|cans?|sticks?|pinch|handful)"
)
AMOUNT_START = re.compile(rf"^{NUMBER}", re.IGNORECASE)
AMOUNT_WITH_UNIT = re.compile(rf"^{NUMBER}[\d\s./–-]*[¼½¾⅓⅔⅛⅜⅝⅞]?\s*{UNIT}\b", re.IGNORECASE)
NUMBERED = re.compile(r"^(?:step\s*)?\d{1,2}\s*[.):]\s*(?=[^\W\d])|^\d{1,2}\ufe0f?\u20e3\s*", re.IGNORECASE)
BULLET = re.compile(r"^[-–*•▪●✅✔]\ufe0f?\s*")
INGREDIENT_HEADING = re.compile(
    r"^\W*(?:the\s+)?(?:ingredients?(?:\s+list)?|(?:what|all) you(?:['’]ll)?\s+need|you(?:['’]ll)?\s+need|shopping list)\b"
    r"([^:]{0,40})(?::(.*))?$",
    re.IGNORECASE,
)
STEP_HEADING = re.compile(
    r"^\W*(?:cooking\s+|the\s+)?(?:instructions?|directions?|method|steps?|preparation|how to(?:\s+make(?:\s+it)?)?)\s*"
    r"(?:\([^)]*\))?\s*(?::(.*)|\W*)$",
    re.IGNORECASE,
)
# Clutter that comes along when copying from a recipe site
PAGE_CLUTTER = re.compile(
    r"^(?:(?:\d+/\d+|[\d.½]+)x(?:\s+[\d./½]+x)*|cook mode.*|\(?keep screen awake\)?|original recipe .*yields.*|"
    r"(?:de)?select all|local offers|jump to .*|(?:allrecipes|dotdash meredith|people inc)\b.*)$",
    re.IGNORECASE,
)
PAGE_END = re.compile(r"^(?:nutrition (?:facts|information)\b.*|i made it|rate (?:it|this recipe)|reviews?(?: \(.*)?|you['’]ll also love)$", re.IGNORECASE)
PROMO = re.compile(r"\b(follow (?:me|for|@)|subscribe|link in (?:my )?bio|save (?:this|for later)|use code)\b", re.IGNORECASE)
LINK = re.compile(r"https?://[^\s)>\]]+|\b(?:[a-z0-9-]+\.)+(?:com|net|org|co|uk|ca|au)/[^\s)>\]]+", re.IGNORECASE)
FACEBOOK_VIDEO_ID = re.compile(r"/reel/(\d+)|/videos/(?:[^/?]+/)?(\d+)|[?&]v=(\d+)")


def _with_scheme(url: str) -> str:
    url = url.strip()
    return url if "://" in url else f"https://{url}"


def _on_host(url: str, domain: str) -> bool:
    host = (urlparse(_with_scheme(url)).hostname or "").lower()
    return host == domain or host.endswith(f".{domain}")


def social_platform(url: str) -> str | None:
    """Return "tiktok" or "facebook" for links this module can read, else None."""
    return next((name for domain, name in SOCIAL_HOSTS.items() if _on_host(url, domain)), None)


def extract_social_recipe(url: str, recipe_title: str | None = None) -> RecipeSiteExtraction:
    """Read a TikTok or Facebook caption and pull a recipe out of it."""
    platform = social_platform(url)
    if not platform:
        raise ValueError("Only TikTok and Facebook links can be read here.")

    result = RecipeSiteExtraction(url=_with_scheme(url), recipe_title=recipe_title)
    try:
        (_read_tiktok if platform == "tiktok" else _read_facebook)(result)
    except Exception as exc:
        logger.warning(f"Could not read {platform} post: {exc}")

    if not result.description:
        result.recipe_status = "video_only"
        result.warnings.append(
            f"{SITE_NAMES[platform]} did not share this post's caption, so I only saved the link. "
            "Copy the caption, then use **Paste recipe text** to add the recipe."
        )
        return result

    result.extraction_sources.append(f"{platform}_caption")
    result.ingredients, result.instructions = parse_caption(result.description)
    result.source_links = _caption_links(result.description)
    if not (result.ingredients and result.instructions):
        _follow_recipe_link(result)

    result.recipe_title = result.recipe_title or _caption_title(result.description)
    result.title = result.title or result.recipe_title
    result.tags = result.tags or _tags(result)
    _classify(result)
    return result


# ---------------------------------------------------------------------------
# Reading captions
# ---------------------------------------------------------------------------

def _read_tiktok(result: RecipeSiteExtraction) -> None:
    _, html = fetch_page(result.url)
    match = re.search(
        r'<script[^>]+id="__UNIVERSAL_DATA_FOR_REHYDRATION__"[^>]*>(.*?)</script>', html, re.DOTALL
    )
    if not match:
        return
    scope = json.loads(match.group(1)).get("__DEFAULT_SCOPE__") or {}
    detail = scope.get("webapp.video-detail") or {}
    item = (detail.get("itemInfo") or {}).get("itemStruct") or {}
    if not item:
        return

    # "contents" keeps the caption's line breaks; "desc" flattens them
    lines = [part.get("desc") or "" for part in item.get("contents") or []]
    result.description = "\n".join(lines).strip() or (item.get("desc") or "").strip()
    author = item.get("author") or {}
    result.channel = author.get("nickname") or author.get("uniqueId")
    result.video_id = item.get("id")
    if result.video_id and author.get("uniqueId"):
        # One address per video, so short links and full links count as duplicates
        result.url = f"https://www.tiktok.com/@{author['uniqueId']}/video/{result.video_id}"


def _facebook_video_id(url: str) -> str | None:
    match = FACEBOOK_VIDEO_ID.search(unquote(url))
    return next(filter(None, match.groups()), None) if match else None


def _read_facebook(result: RecipeSiteExtraction) -> None:
    # Facebook rejects /reel/ pages without a browser, but serves the same video at /watch
    def watch_url(video_id: str) -> str:
        return f"https://www.facebook.com/watch/?v={video_id}"

    video_id = _facebook_video_id(result.url)
    try:
        final_url, html = fetch_page(watch_url(video_id) if video_id else result.url)
    except FetchError as exc:
        # A share link that redirected to a /reel/ page
        final_url, html = exc.url, ""

    caption, channel = _parse_facebook_page(html)
    if not caption and not video_id:
        video_id = _facebook_video_id(final_url)
        if video_id:
            _, html = fetch_page(watch_url(video_id))
            caption, channel = _parse_facebook_page(html)

    video_id = video_id or _facebook_video_id(final_url)
    result.description = caption
    result.channel = channel
    result.video_id = video_id
    if video_id:
        result.url = watch_url(video_id)


def _parse_facebook_page(html: str) -> tuple[str, str | None]:
    """Return (caption, page name). The page title is "<caption> | <page name>"."""
    match = re.search(r"<title[^>]*>(.*?)</title>", html, re.DOTALL | re.IGNORECASE)
    caption, _, channel = unescape(match.group(1)).strip().rpartition(" | ") if match else ("", "", "")
    if channel.strip().lower() == "facebook":
        return "", None  # the generic page shown for private or deleted posts

    match = re.search(r'<meta[^>]+property="og:description"[^>]+content="([^"]*)"', html)
    og_description = unescape(match.group(1)).strip() if match and caption else ""
    # Facebook sometimes serves a broken character where a line break was
    caption = max(caption, og_description, key=len).replace("\ufffd", "\n")
    return caption.strip(), channel.strip() or None


# ---------------------------------------------------------------------------
# Turning a caption into a recipe
# ---------------------------------------------------------------------------

def _caption_lines(caption: str) -> list[str]:
    """Split a caption into clean lines, including captions typed as one long line."""
    lines = []
    caption = re.sub(r"[\u200b-\u200f\u202a-\u202e]", "", caption).replace("\xa0", " ")
    for line in caption.splitlines():
        line = re.sub(r"(?:\s*#[^\s#]+)+\s*$", "", line.strip())
        if len(line) > 120:
            line = re.sub(
                r"\s+(?=(?:ingredients?|instructions?|directions?|method|cooking steps)\b[^:.]{0,20}:)",
                "\n", line, flags=re.IGNORECASE,
            )
            if len(re.findall(r"\s[-•]\s*\S", line)) >= 3:
                line = re.sub(r"\s+(?=[-•]\s*\S)", "\n", line)
            if len(re.findall(r"(?:^|\s)\d{1,2}[.)]\s+\D", line)) >= 2:
                line = re.sub(r"\s+(?=\d{1,2}[.)]\s+\D)", "\n", line)
        lines.extend(part.strip() for part in line.split("\n") if part.strip())
    return lines


def _split_inline(text: str) -> list[str]:
    """Split "2 eggs, 1 cup flour (plain, sifted)" on commas outside brackets."""
    return [part.strip(" .") for part in re.split(r",\s*(?![^()]*\))", text) if part.strip(" .")]


def parse_caption(caption: str) -> tuple[list[str], list[str]]:
    """Return (ingredients, steps) found in a caption."""
    ingredients: list[str] = []
    steps: list[str] = []
    section = None  # "ingredients", "steps" or None
    guessed_steps = False  # in steps without having seen a heading or number
    numbered_steps = False  # steps are numbered, so a bulleted amount starts another ingredient list

    for line in _caption_lines(caption):
        if PAGE_CLUTTER.match(line):
            continue
        if steps and PAGE_END.match(line):
            break
        heading = INGREDIENT_HEADING.match(line)
        if heading and (heading.group(2) is not None or len(line.split()) <= 5):
            section, guessed_steps, numbered_steps = "ingredients", False, False
            ingredients.extend(_split_inline(heading.group(2) or ""))
            continue
        heading = STEP_HEADING.match(line)
        if heading:
            section, guessed_steps, numbered_steps = "steps", False, False
            if (heading.group(1) or "").strip():
                steps.append(heading.group(1).strip())
            continue
        if PROMO.search(line) or LINK.search(line) or re.fullmatch(r"@\S+", BULLET.sub("", line)):
            continue

        if NUMBERED.match(line):
            section, guessed_steps, numbered_steps = "steps", False, True
            steps.append(NUMBERED.sub("", line).strip())
            continue

        text = BULLET.sub("", line).strip()
        if not text:
            continue
        is_bullet = text != line
        words = len(text.split())

        if section is None:
            if AMOUNT_WITH_UNIT.match(text):
                section = "ingredients"
            else:
                continue
        elif section == "ingredients":
            is_item = is_bullet or AMOUNT_START.match(text) or text.lower().startswith("note")
            # e.g. "For the rub: 1 tsp salt, 1 tsp paprika, ..."
            is_item = is_item or AMOUNT_WITH_UNIT.match(text.partition(":")[2].strip())
            if words > 12 and not is_item:
                section, guessed_steps = "steps", True  # prose after the list
        elif guessed_steps and words <= 12 and AMOUNT_WITH_UNIT.match(text):
            section, guessed_steps = "ingredients", False
        elif numbered_steps and is_bullet and words <= 12 and AMOUNT_START.match(text):
            section, numbered_steps = "ingredients", False  # e.g. "Filling" after the dough's steps

        if section == "ingredients":
            ingredients.append(text)
        elif words >= 3:
            steps.append(text)

    return ingredients, steps


def recipe_from_text(text: str) -> RecipeSiteExtraction:
    """Read a recipe someone pasted, such as a caption or part of a web page."""
    result = RecipeSiteExtraction(url="", description=text.strip())
    result.ingredients, result.instructions = parse_caption(text)
    if result.ingredients or result.instructions:
        result.recipe_title = _caption_title(text)
        if result.recipe_title and (
            INGREDIENT_HEADING.match(result.recipe_title) or AMOUNT_START.match(result.recipe_title)
        ):
            result.recipe_title = None
        result.tags = _tags(result)
    return result


def _caption_title(caption: str) -> str | None:
    """Use the caption's first line as a title."""
    first = next(iter(_caption_lines(caption)), "")
    if len(first) > 60:
        first = re.split(r"(?<=[.!?])\s", first)[0]
    return first[:100].strip() or None


def _tags(result: RecipeSiteExtraction) -> list[str]:
    """Tag by title and ingredients; steps mislead ("cookie sheet" is not dessert)."""
    tags = detect_tags(" ".join([result.recipe_title or "", *result.ingredients]).lower())
    appliances = [tag for tag in detect_tags(result.description.lower()) if tag in ("slow-cooker", "air-fryer")]
    return list(dict.fromkeys(tags + appliances))


def _caption_links(caption: str) -> list[str]:
    links = [_with_scheme(link.rstrip(".,;!")) for link in LINK.findall(caption)]
    return list(dict.fromkeys(links))


def _recipe_links(result: RecipeSiteExtraction) -> list[str]:
    return [
        link for link in result.source_links
        if not any(_on_host(link, host) for host in IGNORED_LINK_HOSTS)
    ]


def _follow_recipe_link(result: RecipeSiteExtraction) -> None:
    """Fill the recipe from a site linked in the caption, if that page has a fuller one."""
    for link in _recipe_links(result)[:MAX_LINKS_TO_FOLLOW]:
        linked = extract_recipe_site(link)
        if linked.ingredients and linked.instructions:
            result.ingredients = linked.ingredients
            result.instructions = linked.instructions
            result.tags = linked.tags
            result.recipe_title = result.recipe_title or linked.recipe_title
            result.extraction_sources.append("linked_recipe_site")
            return


def _classify(result: RecipeSiteExtraction) -> None:
    if result.ingredients and result.instructions:
        result.recipe_status = "complete_recipe"
        result.confidence = "high" if "linked_recipe_site" in result.extraction_sources else "medium"
    elif result.ingredients or result.instructions:
        result.recipe_status = "partial_recipe"
        result.confidence = "medium"
    else:
        result.recipe_status = "video_only"
        result.confidence = "low"
        links = _recipe_links(result)
        if links:
            hint = f"The caption links to {links[0]}, but I could not read a recipe there."
        else:
            hint = "The caption has no written recipe. If you have it, use **Paste recipe text** to add it."
        result.warnings.append(hint)


def main() -> None:
    parser = argparse.ArgumentParser(description="Extract a recipe from a TikTok or Facebook post.")
    parser.add_argument("url", help="TikTok or Facebook URL")
    parser.add_argument("--title", help="Canonical recipe title supplied by the user")
    args = parser.parse_args()
    print(json.dumps(extract_social_recipe(args.url, args.title).as_dict(), indent=2, ensure_ascii=False))


if __name__ == "__main__":
    main()
