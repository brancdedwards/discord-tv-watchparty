"""
Discord slash commands for recipe capture and extraction.
"""
from __future__ import annotations

import asyncio
from datetime import datetime
import logging
from urllib.parse import urlparse

import discord
from discord import app_commands
from discord.ext import commands

from utils.embed_formatter import EmbedFormatter
from utils.db_bridge import DatabaseBridge
from utils.youtube_recipe_extractor import extract_youtube_recipe
from utils.recipe_site_extractor import extract_recipe_site, title_from_url
from utils.social_recipe_extractor import extract_social_recipe, recipe_from_text, social_platform

logger = logging.getLogger(__name__)

PAGE_SIZE = 10
MAX_INGREDIENTS_SHOWN = 12
MAX_STEPS_SHOWN = 6
EMBED_FIELD_LIMIT = 1024
FULL_RECIPE_PAGE_LENGTH = 4000  # Discord allows 4096 in an embed description


def _is_youtube_url(url: str) -> bool:
    lowered = url.lower()
    return "youtube.com/" in lowered or "youtu.be/" in lowered


def _format_source_labels(sources: list[str]) -> str:
    labels = {
        "youtube_api_description": "YouTube description",
        "youtube_oembed": "YouTube video metadata",
        "watch_page_description": "YouTube watch page",
        "caption_transcript": "captions/transcript",
        "youtube_api_comments": "YouTube comments",
        "schema_org_recipe": "recipe site data",
        "tiktok_caption": "TikTok caption",
        "facebook_caption": "Facebook caption",
        "linked_recipe_site": "recipe site linked in the caption",
    }
    return ", ".join(labels.get(source, source.replace("_", " ")) for source in sources)


def _safe_embed_title(title: str | None, fallback: str = "Recipe idea") -> str:
    clean_title = (title or fallback).strip() or fallback
    return EmbedFormatter.truncate(clean_title, 256)


def _safe_embed_url(url: str | None) -> str | None:
    if not url:
        return None
    parsed = urlparse(url.strip())
    if parsed.scheme in {"http", "https"} and parsed.netloc:
        return url.strip()
    return None


def _log_missed(interaction: discord.Interaction, context: str) -> None:
    """Explain a click Discord would not let us answer, using its age to tell why."""
    age = (discord.utils.utcnow() - interaction.created_at).total_seconds()
    if age < 2.5:
        reason = "it was still fresh, so another copy of the bot may have answered first"
    else:
        reason = "it reached the bot too late"
    logger.warning("%s could not be answered %.1fs after the click: %s", context, age, reason)


async def _safe_defer(
    interaction: discord.Interaction,
    *,
    ephemeral: bool = False,
    thinking: bool = False,
    context: str = "recipe interaction",
) -> bool:
    if interaction.response.is_done():
        return True
    try:
        await interaction.response.defer(ephemeral=ephemeral, thinking=thinking)
        return True
    except discord.NotFound:
        _log_missed(interaction, context)
        return False
    except discord.HTTPException as exc:
        if getattr(exc, "code", None) == 40060:
            # This process had not answered yet (checked above), so another copy did.
            _log_missed(interaction, context)
            return False
        logger.exception("Failed to defer %s", context)
        return False


async def _open_modal(interaction: discord.Interaction, modal: discord.ui.Modal, context: str) -> None:
    try:
        await interaction.response.send_modal(modal)
    except discord.NotFound:
        _log_missed(interaction, context)
    except discord.HTTPException as exc:
        if exc.code != 40060:
            raise
        _log_missed(interaction, context)


def _recipe_next_step(extraction) -> str:
    if extraction.recipe_status == "complete_recipe":
        return "I found ingredients and steps. Give it a quick review before treating it as final."
    if extraction.recipe_status == "partial_recipe":
        if extraction.ingredients and not extraction.instructions:
            return "I found ingredients, but no written steps. Add notes if you want this to become a full recipe."
        if extraction.instructions and not extraction.ingredients:
            return "I found possible steps, but no ingredient list. Add notes if you want this to become a full recipe."
        return "I found some recipe text, but it may need notes or missing steps filled in."
    if extraction.recipe_status == "video_only":
        return "I found the video, but not ingredients or steps. Add notes if you want this to become a searchable recipe."
    if extraction.recipe_status == "inspiration_only":
        return "I saved this as an idea. Add a recipe name, ingredients, or notes when you have them."
    return "Review this before saving it as a recipe."


def _clean_video_description(description: str) -> str:
    lines = []
    for line in description.splitlines():
        stripped = line.strip()
        lowered = stripped.lower()
        if not stripped:
            continue
        if stripped.startswith(("http://", "https://", "www.")):
            continue
        if any(marker in lowered for marker in ["follow me", "instagram:", "tik tok:", "twitter:", "facebook:", "subreddit:"]):
            continue
        lines.append(stripped)
    return "\n".join(lines)


def _format_captured_time(captured_at: str | None) -> str:
    if not captured_at:
        return "Captured just now"
    try:
        captured = datetime.fromisoformat(captured_at)
        return f"Captured {discord.utils.format_dt(captured, style='f')}"
    except ValueError:
        return "Captured just now"


def _snapshot_text(extraction) -> str:
    description = _clean_video_description(extraction.description)
    if not description:
        return ""
    return EmbedFormatter.truncate(description, 700)


def _format_recipe_extraction_embed(extraction, submitted_by) -> discord.Embed:
    status_labels = {
        "complete_recipe": "Complete recipe",
        "partial_recipe": "Partial recipe",
        "video_only": "Video/recipe idea",
        "inspiration_only": "Idea saved",
        "not_recipe": "Not a recipe",
    }
    status_label = status_labels.get(extraction.recipe_status, extraction.recipe_status)

    color = {
        "complete_recipe": discord.Color.green(),
        "partial_recipe": discord.Color.gold(),
        "video_only": discord.Color.blurple(),
        "inspiration_only": discord.Color.light_grey(),
        "not_recipe": discord.Color.red(),
    }.get(extraction.recipe_status, discord.Color.blurple())

    title = _safe_embed_title(extraction.recipe_title or extraction.title)
    embed = discord.Embed(title=title, url=_safe_embed_url(extraction.url), color=color)
    try:
        embed.timestamp = datetime.fromisoformat(extraction.captured_at)
    except (TypeError, ValueError):
        embed.timestamp = discord.utils.utcnow()
    source_text = _format_source_labels(extraction.extraction_sources) or "No extractable source found"
    embed.description = (
        f"**Status:** {status_label}\n"
        f"**Confidence:** {extraction.confidence.title()}\n"
        f"**Source:** {source_text}\n"
        f"**Snapshot:** {_format_captured_time(extraction.captured_at)}"
    )

    if extraction.title and extraction.title != title:
        embed.add_field(
            name="YouTube Title",
            value=EmbedFormatter.truncate(extraction.title, 256),
            inline=False,
        )

    if extraction.channel:
        embed.add_field(name="Channel", value=extraction.channel, inline=True)

    if extraction.tags:
        embed.add_field(name="Tags", value=", ".join(extraction.tags[:8]), inline=True)

    if extraction.recipe_status == "partial_recipe":
        missing_parts = []
        if not extraction.ingredients:
            missing_parts.append("ingredients")
        if not extraction.instructions:
            missing_parts.append("steps")
        if missing_parts:
            embed.add_field(
                name="Recipe Text",
                value=f"Found partial recipe text. Missing: {', '.join(missing_parts)}.",
                inline=False,
            )

    if extraction.recipe_status == "video_only" and not extraction.ingredients and not extraction.instructions:
        snapshot = _snapshot_text(extraction)
        if snapshot:
            embed.add_field(
                name="Source Snapshot",
                value=snapshot,
                inline=False,
            )
        if extraction.title and "#shorts" in extraction.title.lower():
            embed.add_field(
                name="Shorts Note",
                value="YouTube Shorts often do not include full recipe text, so this is saved as a video idea.",
                inline=False,
            )

    if extraction.recipe_status in {"partial_recipe", "inspiration_only"} and not extraction.ingredients:
        snapshot = _snapshot_text(extraction)
        if snapshot:
            embed.add_field(
                name="Source Snapshot",
                value=snapshot,
                inline=False,
            )

    if extraction.source_links:
        links = "\n".join(extraction.source_links[:3])
        if len(extraction.source_links) > 3:
            links += f"\n...and {len(extraction.source_links) - 3} more"
        embed.add_field(
            name="Links Found",
            value=EmbedFormatter.truncate(links, 700),
            inline=False,
        )

    if extraction.ingredients:
        ingredients = "\n".join(f"- {ingredient}" for ingredient in extraction.ingredients[:12])
        if len(extraction.ingredients) > 12:
            ingredients += f"\n...and {len(extraction.ingredients) - 12} more"
        embed.add_field(
            name="Ingredients Found",
            value=EmbedFormatter.truncate(ingredients),
            inline=False,
        )

    if extraction.instructions:
        steps = "\n".join(f"{index}. {step}" for index, step in enumerate(extraction.instructions[:6], 1))
        if len(extraction.instructions) > 6:
            steps += f"\n...and {len(extraction.instructions) - 6} more"
        embed.add_field(
            name="Steps Found",
            value=EmbedFormatter.truncate(steps),
            inline=False,
        )

    if extraction.warnings:
        embed.add_field(
            name="Warnings",
            value=EmbedFormatter.truncate("\n".join(extraction.warnings[:2])),
            inline=False,
        )

    embed.add_field(
        name="Next Step",
        value=_recipe_next_step(extraction),
        inline=False,
    )
    embed.set_footer(text=f"Submitted by {submitted_by.display_name}")
    return embed


def _recipe_status_label(status: str) -> str:
    labels = {
        "complete_recipe": "Complete recipe",
        "partial_recipe": "Partial recipe",
        "video_only": "Video idea",
        "inspiration_only": "Idea saved",
        "idea_saved": "Idea saved",
        "needs_review": "Needs review",
    }
    return labels.get(status, status.replace("_", " ").title())


def _recipe_color(status: str) -> discord.Color:
    return {
        "complete_recipe": discord.Color.green(),
        "partial_recipe": discord.Color.gold(),
        "video_only": discord.Color.blurple(),
        "inspiration_only": discord.Color.light_grey(),
        "idea_saved": discord.Color.light_grey(),
        "needs_review": discord.Color.gold(),
    }.get(status, discord.Color.blurple())


def _recipe_sort_label(sort: str) -> str:
    labels = {
        "newest": "Newest first",
        "oldest": "Oldest first",
        "title_asc": "Title A-Z",
        "title_desc": "Title Z-A",
        "updated": "Recently updated",
    }
    return labels.get(sort, labels["oldest"])


def _display_index(page: int, position: int, page_size: int = PAGE_SIZE) -> int:
    return ((max(page, 1) - 1) * page_size) + position + 1


def _recipe_from_extraction(
    extraction,
    added_by: str,
    notes: str | None = None,
    source_type: str = "youtube",
) -> dict:
    return {
        "title": extraction.recipe_title or extraction.title or "Recipe idea",
        "source_url": extraction.url,
        "source_type": source_type,
        "source_video_id": getattr(extraction, "video_id", None),
        "source_title": extraction.title,
        "channel": extraction.channel,
        "status": extraction.recipe_status,
        "confidence": extraction.confidence,
        "added_by": added_by,
        "notes": notes,
        "source_description": extraction.description,
        "source_links": extraction.source_links,
        "ingredients": extraction.ingredients,
        "instructions": extraction.instructions,
        "tags": extraction.tags,
        "extraction_sources": extraction.extraction_sources,
        "warnings": extraction.warnings,
        "captured_at": extraction.captured_at,
    }


def _manual_recipe_payload(
    title: str,
    added_by: str,
    url: str | None = None,
    notes: str | None = None,
) -> dict:
    return {
        "title": title,
        "source_url": url,
        "source_type": "link" if url else "manual",
        "status": "idea_saved",
        "confidence": "low",
        "added_by": added_by,
        "notes": notes,
        "source_links": [url] if url else [],
    }


def _format_saved_recipe_embed(recipe: dict) -> discord.Embed:
    embed = discord.Embed(
        title=_safe_embed_title(recipe.get("title")),
        url=_safe_embed_url(recipe.get("source_url")),
        color=_recipe_color(recipe.get("status")),
        description=(
            f"**ID:** `{recipe['recipe_id']}`\n"
            f"**Status:** {_recipe_status_label(recipe.get('status'))}\n"
            f"**Confidence:** {(recipe.get('confidence') or 'low').title()}"
        ),
    )
    if recipe.get("added_at"):
        embed.timestamp = recipe["added_at"]
    if recipe.get("channel"):
        embed.add_field(name="Channel", value=recipe["channel"], inline=True)
    if recipe.get("tags"):
        embed.add_field(name="Tags", value=", ".join(recipe["tags"][:8]), inline=True)
    if recipe.get("notes"):
        embed.add_field(name="Notes", value=EmbedFormatter.truncate(recipe["notes"]), inline=False)
    if recipe.get("status") == "partial_recipe":
        missing = []
        if not recipe.get("ingredients"):
            missing.append("ingredients")
        if not recipe.get("instructions"):
            missing.append("steps")
        if missing:
            embed.add_field(name="Recipe Text", value=f"Missing: {', '.join(missing)}.", inline=False)
    for name, lines, limit in (
        ("Ingredients", _ingredient_lines(recipe), MAX_INGREDIENTS_SHOWN),
        ("Steps", _step_lines(recipe), MAX_STEPS_SHOWN),
    ):
        if lines:
            text = "\n".join(lines[:limit])
            if len(lines) > limit:
                text += f"\n...and {len(lines) - limit} more"
            embed.add_field(name=name, value=EmbedFormatter.truncate(text), inline=False)
    if recipe.get("source_links"):
        links = "\n".join(recipe["source_links"][:3])
        if len(recipe["source_links"]) > 3:
            links += f"\n...and {len(recipe['source_links']) - 3} more"
        embed.add_field(name="Links", value=EmbedFormatter.truncate(links, 700), inline=False)
    embed.set_footer(text=f"Added by {recipe.get('added_by') or 'Unknown'}")
    return embed


def _ingredient_lines(recipe: dict) -> list[str]:
    return [f"- {item}" for item in recipe.get("ingredients") or []]


def _step_lines(recipe: dict) -> list[str]:
    return [f"{index}. {step}" for index, step in enumerate(recipe.get("instructions") or [], 1)]


def _is_cut_off(recipe: dict) -> bool:
    """True when the saved-recipe card cannot show the whole recipe."""
    ingredients, steps = _ingredient_lines(recipe), _step_lines(recipe)
    return (
        len(ingredients) > MAX_INGREDIENTS_SHOWN
        or len(steps) > MAX_STEPS_SHOWN
        or any(
            len(text) > EMBED_FIELD_LIMIT
            for text in ("\n".join(ingredients), "\n".join(steps), recipe.get("notes") or "")
        )
    )


def _full_recipe_embeds(recipe: dict) -> list[discord.Embed]:
    """The whole recipe, split over as many embeds as Discord's size limit needs."""
    lines = []
    for heading, section in (
        ("Ingredients", _ingredient_lines(recipe)),
        ("Steps", _step_lines(recipe)),
        ("Notes", (recipe.get("notes") or "").splitlines()),
    ):
        if section:
            lines += [f"**{heading}**", *section, ""]

    pages = [""]
    for line in lines:
        for start in range(0, max(len(line), 1), FULL_RECIPE_PAGE_LENGTH):
            part = line[start:start + FULL_RECIPE_PAGE_LENGTH]
            if len(pages[-1]) + len(part) + 1 > FULL_RECIPE_PAGE_LENGTH:
                pages.append("")
            pages[-1] += part + "\n"

    embeds = [
        discord.Embed(description=page.strip(), color=_recipe_color(recipe.get("status")))
        for page in pages if page.strip()
    ] or [discord.Embed(description="No ingredients or steps saved yet.")]
    embeds[0].title = _safe_embed_title(recipe.get("title"))
    embeds[0].url = _safe_embed_url(recipe.get("source_url"))
    return embeds


class ShowFullRecipeButton(
    discord.ui.DynamicItem[discord.ui.Button],
    template=r"recipe_full:(?P<recipe_id>\d+)",
):
    """Shows the whole recipe privately. The ID is in the button, so it survives restarts."""

    def __init__(self, recipe_id: int):
        super().__init__(
            discord.ui.Button(
                label="Show full recipe",
                style=discord.ButtonStyle.primary,
                custom_id=f"recipe_full:{recipe_id}",
            )
        )
        self.recipe_id = recipe_id

    @classmethod
    async def from_custom_id(cls, interaction: discord.Interaction, item: discord.ui.Button, match):
        return cls(int(match["recipe_id"]))

    async def callback(self, interaction: discord.Interaction):
        if not await _safe_defer(interaction, ephemeral=True, thinking=True, context="Show full recipe"):
            return
        recipe = await asyncio.to_thread(DatabaseBridge.get_recipe, self.recipe_id)
        if not recipe:
            await interaction.followup.send(
                embed=EmbedFormatter.format_error("I could not open that recipe. It may have been removed."),
                ephemeral=True,
            )
            return
        for embed in _full_recipe_embeds(recipe):
            await interaction.followup.send(embed=embed, ephemeral=True)


def _is_incomplete(recipe: dict) -> bool:
    return not (recipe.get("ingredients") and recipe.get("instructions"))


def _merge_pasted_text(recipe: dict, text: str) -> dict:
    """Return the recipe fields that pasted text changes. Text that is not a recipe goes in the notes."""
    pasted = recipe_from_text(text)
    if not (pasted.ingredients or pasted.instructions):
        return {"notes": "\n\n".join(filter(None, [recipe.get("notes"), text.strip()]))}

    changes = {
        "ingredients": pasted.ingredients or recipe.get("ingredients") or [],
        "instructions": pasted.instructions or recipe.get("instructions") or [],
        "tags": list(dict.fromkeys([*(recipe.get("tags") or []), *pasted.tags])),
    }
    changes["status"] = "partial_recipe" if _is_incomplete(changes) else "complete_recipe"
    title = pasted.recipe_title or title_from_url(recipe.get("source_url"))
    if title and recipe.get("title") in (None, "", "Recipe idea"):
        changes["title"] = title
    return changes


async def _add_text_and_reply(interaction: discord.Interaction, recipe_id: int, text: str):
    """Add pasted recipe text to a saved recipe and show the result."""
    recipe = await asyncio.to_thread(DatabaseBridge.get_recipe, recipe_id)
    changes = _merge_pasted_text(recipe, text) if recipe else {}
    if not recipe or not await asyncio.to_thread(DatabaseBridge.update_recipe, recipe_id, **changes):
        await interaction.followup.send(
            embed=EmbedFormatter.format_error("I could not update that recipe. It may have been removed."),
            ephemeral=True,
        )
        return
    if "ingredients" in changes:
        note = f"Added {len(changes['ingredients'])} ingredients and {len(changes['instructions'])} steps."
    else:
        note = "I could not find ingredients or steps in that text, so I added it to the notes."
    message = _saved_recipe_message({**recipe, **changes})
    message["embed"].add_field(name="Updated", value=note, inline=False)
    await interaction.followup.send(**message)


class PasteRecipeModal(discord.ui.Modal, title="Paste recipe text"):
    text_input = discord.ui.TextInput(
        label="Recipe text",
        placeholder="Paste the caption or recipe. I will sort out the ingredients and steps.",
        max_length=4000,
        style=discord.TextStyle.paragraph,
    )

    def __init__(self, recipe_id: int):
        super().__init__()
        self.recipe_id = recipe_id

    async def on_submit(self, interaction: discord.Interaction):
        if await _safe_defer(interaction, thinking=True, context="Paste recipe text"):
            await _add_text_and_reply(interaction, self.recipe_id, self.text_input.value)


class PasteRecipeButton(
    discord.ui.DynamicItem[discord.ui.Button],
    template=r"recipe_paste:(?P<recipe_id>\d+)",
):
    """Fills in a saved recipe from pasted text. Also survives restarts."""

    def __init__(self, recipe_id: int):
        super().__init__(
            discord.ui.Button(
                label="Paste recipe text",
                style=discord.ButtonStyle.secondary,
                custom_id=f"recipe_paste:{recipe_id}",
            )
        )
        self.recipe_id = recipe_id

    @classmethod
    async def from_custom_id(cls, interaction: discord.Interaction, item: discord.ui.Button, match):
        return cls(int(match["recipe_id"]))

    async def callback(self, interaction: discord.Interaction):
        await _open_modal(interaction, PasteRecipeModal(self.recipe_id), "Paste recipe text button")


def _saved_recipe_message(recipe: dict) -> dict:
    """Arguments for sending a saved recipe: its card, plus the buttons that apply to it."""
    message = {"embed": _format_saved_recipe_embed(recipe)}
    buttons = []
    if _is_cut_off(recipe):
        buttons.append(ShowFullRecipeButton(recipe["recipe_id"]))
    if _is_incomplete(recipe):
        buttons.append(PasteRecipeButton(recipe["recipe_id"]))
    if buttons:
        message["view"] = discord.ui.View(timeout=None)
        for button in buttons:
            message["view"].add_item(button)
    return message


def _format_recipe_list_embed(
    recipes: list,
    total: int,
    page: int,
    query: str | None = None,
    sort: str = "oldest",
) -> discord.Embed:
    title = "Saved Recipes" if not query else f"Recipe Search: {query}"
    embed = discord.Embed(
        title=title,
        color=discord.Color.green(),
        description=f"Page {page} • {total} saved recipe{'s' if total != 1 else ''} • {_recipe_sort_label(sort)}",
    )
    if not recipes:
        embed.description = "No recipes found yet."
        return embed

    for index, recipe in enumerate(recipes):
        bits = [
            f"`{_display_index(page, index)}`",
            _recipe_status_label(recipe.get("status")),
        ]
        if recipe.get("ingredients"):
            bits.append(f"{len(recipe['ingredients'])} ingredients")
        if recipe.get("tags"):
            bits.append(", ".join(recipe["tags"][:3]))
        embed.add_field(
            name=recipe["title"][:256],
            value=" • ".join(bits),
            inline=False,
        )
    return embed


class RecipeListView(discord.ui.View):
    """Interactive recipe list with detail selection and pagination."""

    def __init__(
        self,
        cog: "RecipeCommandsCog",
        recipes: list,
        page: int,
        total_pages: int,
        query: str | None = None,
        sort: str = "oldest",
        ephemeral: bool = False,
    ):
        super().__init__(timeout=300)
        self.cog = cog
        self.recipes = recipes
        self.page = page
        self.total_pages = total_pages
        self.query = query
        self.sort = sort
        self.ephemeral = ephemeral

        sort_select = discord.ui.Select(
            placeholder=f"Sort: {_recipe_sort_label(sort)}",
            min_values=1,
            max_values=1,
            options=[
                discord.SelectOption(label="Oldest first", value="oldest", default=sort == "oldest"),
                discord.SelectOption(label="Newest first", value="newest", default=sort == "newest"),
                discord.SelectOption(label="Title A-Z", value="title_asc", default=sort == "title_asc"),
                discord.SelectOption(label="Title Z-A", value="title_desc", default=sort == "title_desc"),
                discord.SelectOption(label="Recently updated", value="updated", default=sort == "updated"),
            ],
            row=0,
        )
        sort_select.callback = self._change_sort
        self.add_item(sort_select)

        if recipes:
            select = discord.ui.Select(
                placeholder="Open recipe details",
                min_values=1,
                max_values=1,
                options=[
                    discord.SelectOption(
                        label=recipe["title"][:100],
                        value=str(recipe["recipe_id"]),
                        description=f"{_display_index(page, index)} • {_recipe_status_label(recipe.get('status'))}"[:100],
                    )
                    for index, recipe in enumerate(recipes[:25])
                ],
                row=1,
            )
            select.callback = self._select_recipe
            self.add_item(select)

        if page > 1:
            back_button = discord.ui.Button(label="Back", style=discord.ButtonStyle.secondary, row=2)
            back_button.callback = self._back
            self.add_item(back_button)

        if page < total_pages:
            next_button = discord.ui.Button(label="Next", style=discord.ButtonStyle.secondary, row=2)
            next_button.callback = self._next
            self.add_item(next_button)

    async def _select_recipe(self, interaction: discord.Interaction):
        recipe_id = int(interaction.data["values"][0])
        recipe = next(
            (recipe for recipe in self.recipes if recipe.get("recipe_id") == recipe_id),
            None,
        )
        if recipe:
            try:
                await interaction.response.send_message(
                    **_saved_recipe_message(recipe),
                    ephemeral=self.ephemeral,
                )
            except discord.NotFound:
                logger.warning("Recipe detail selection expired before response")
            except discord.HTTPException:
                logger.exception("Failed to send recipe details from list selection")
            return

        if not await _safe_defer(
            interaction,
            ephemeral=self.ephemeral,
            thinking=True,
            context="Recipe detail selection",
        ):
            return

        try:
            recipe = await asyncio.to_thread(self.cog.db.get_recipe, recipe_id)
            if not recipe:
                await interaction.followup.send(
                    embed=EmbedFormatter.format_error(f"No saved recipe found for ID `{recipe_id}`."),
                    ephemeral=True,
                )
                return

            await interaction.followup.send(
                **_saved_recipe_message(recipe),
                ephemeral=self.ephemeral,
            )
        except Exception:
            logger.exception("Failed to open recipe details")
            await interaction.followup.send(
                embed=EmbedFormatter.format_error("I could not open that recipe right now."),
                ephemeral=True,
            )

    async def _back(self, interaction: discord.Interaction):
        await self._change_page(interaction, self.page - 1)

    async def _next(self, interaction: discord.Interaction):
        await self._change_page(interaction, self.page + 1)

    async def _change_sort(self, interaction: discord.Interaction):
        if not await _safe_defer(interaction, context="Recipe sort interaction"):
            return

        await self.cog.update_recipe_list_message(
            interaction,
            page=1,
            query=self.query,
            sort=interaction.data["values"][0],
            ephemeral=self.ephemeral,
        )

    async def _change_page(self, interaction: discord.Interaction, page: int):
        if not await _safe_defer(interaction, context="Recipe pagination interaction"):
            return

        await self.cog.update_recipe_list_message(
            interaction,
            page=page,
            query=self.query,
            sort=self.sort,
            ephemeral=self.ephemeral,
        )


class RecipeRemoveView(discord.ui.View):
    """Select-based recipe removal list."""

    def __init__(
        self,
        cog: "RecipeCommandsCog",
        recipes: list,
        page: int,
        total_pages: int,
        sort: str = "oldest",
    ):
        super().__init__(timeout=300)
        self.cog = cog
        self.recipes = recipes
        self.page = page
        self.total_pages = total_pages
        self.sort = sort

        if recipes:
            select = discord.ui.Select(
                placeholder="Choose a recipe to remove",
                min_values=1,
                max_values=1,
                options=[
                    discord.SelectOption(
                        label=recipe["title"][:100],
                        value=str(recipe["recipe_id"]),
                        description=f"{_display_index(page, index)} • {_recipe_status_label(recipe.get('status'))}"[:100],
                    )
                    for index, recipe in enumerate(recipes[:25])
                ],
            )
            select.callback = self._remove_selected
            self.add_item(select)

        if page > 1:
            back_button = discord.ui.Button(label="Back", style=discord.ButtonStyle.secondary, row=1)
            back_button.callback = self._back
            self.add_item(back_button)

        if page < total_pages:
            next_button = discord.ui.Button(label="Next", style=discord.ButtonStyle.secondary, row=1)
            next_button.callback = self._next
            self.add_item(next_button)

    async def _remove_selected(self, interaction: discord.Interaction):
        if not await _safe_defer(
            interaction,
            ephemeral=True,
            thinking=True,
            context="Recipe remove selection",
        ):
            return

        recipe_id = int(interaction.data["values"][0])
        await self.cog.remove_recipe_by_id(interaction, recipe_id, ephemeral=True)

    async def _back(self, interaction: discord.Interaction):
        await self._change_page(interaction, self.page - 1)

    async def _next(self, interaction: discord.Interaction):
        await self._change_page(interaction, self.page + 1)

    async def _change_page(self, interaction: discord.Interaction, page: int):
        if not await _safe_defer(
            interaction,
            ephemeral=True,
            thinking=True,
            context="Recipe remove pagination",
        ):
            return

        await self.cog.show_recipe_remove_list(interaction, page=page, sort=self.sort, edit=True)


class AddRecipeModal(discord.ui.Modal, title="Add a recipe"):
    """Modal opened by the pinned recipe panel."""

    url_input = discord.ui.TextInput(
        label="Recipe link",
        placeholder="YouTube, TikTok, Facebook, or recipe page link",
        required=False,
        max_length=500,
    )
    title_input = discord.ui.TextInput(
        label="Recipe name",
        placeholder="Optional, e.g. Marry Me Chicken",
        required=False,
        max_length=120,
    )
    text_input = discord.ui.TextInput(
        label="Recipe text",
        placeholder="Optional. Paste the caption or recipe if the link is a Facebook Share link.",
        required=False,
        max_length=4000,
        style=discord.TextStyle.paragraph,
    )
    notes_input = discord.ui.TextInput(
        label="Notes",
        placeholder="Optional comments, or what looked good",
        required=False,
        max_length=1000,
        style=discord.TextStyle.paragraph,
    )

    def __init__(self, cog: "RecipeCommandsCog"):
        super().__init__()
        self.cog = cog

    async def on_submit(self, interaction: discord.Interaction):
        if not await _safe_defer(interaction, thinking=True, context="Add recipe modal"):
            return
        await self.cog.handle_recipe_submission(
            interaction,
            title=str(self.title_input.value).strip() or None,
            url=str(self.url_input.value).strip() or None,
            notes=str(self.notes_input.value).strip() or None,
            text=str(self.text_input.value).strip() or None,
        )

    async def on_error(self, interaction: discord.Interaction, error: Exception):
        logger.error(
            "Discord UI error in AddRecipeModal",
            exc_info=(type(error), error, error.__traceback__),
        )


class RecipePanelView(discord.ui.View):
    """Persistent recipe channel button panel."""

    def __init__(self, cog: "RecipeCommandsCog"):
        super().__init__(timeout=None)
        self.cog = cog

    @discord.ui.button(
        label="Add Recipe",
        style=discord.ButtonStyle.primary,
        custom_id="recipe_panel:add_recipe",
    )
    async def add_recipe_button(self, interaction: discord.Interaction, button: discord.ui.Button):
        await _open_modal(interaction, AddRecipeModal(self.cog), "Add Recipe button")

    @discord.ui.button(
        label="See Recipes",
        style=discord.ButtonStyle.secondary,
        custom_id="recipe_panel:list_recipes",
    )
    async def list_recipes_button(self, interaction: discord.Interaction, button: discord.ui.Button):
        if not await _safe_defer(
            interaction,
            ephemeral=True,
            thinking=True,
            context="Recipe list interaction",
        ):
            return
        await self.cog.show_recipe_list(interaction, page=1, ephemeral=True)

    @discord.ui.button(
        label="Remove Recipe",
        style=discord.ButtonStyle.danger,
        custom_id="recipe_panel:remove_recipe",
    )
    async def remove_recipe_button(self, interaction: discord.Interaction, button: discord.ui.Button):
        if not await _safe_defer(
            interaction,
            ephemeral=True,
            thinking=True,
            context="Recipe remove interaction",
        ):
            return
        await self.cog.show_recipe_remove_list(interaction, page=1)


class RecipeCommandsCog(commands.Cog):
    """Cog for recipe commands."""

    recipe = app_commands.Group(
        name="recipe",
        description="Save and inspect recipes for The Living Room"
    )

    def __init__(self, bot: commands.Bot):
        self.bot = bot
        self.db = DatabaseBridge()
        self._recipes_schema_ready = False
        self.bot.add_view(RecipePanelView(self))
        self.bot.add_dynamic_items(ShowFullRecipeButton, PasteRecipeButton)

    async def ensure_recipes_ready(self) -> bool:
        """Ensure recipe persistence exists without blocking interaction ACKs."""
        if self._recipes_schema_ready:
            return True
        ready = await asyncio.to_thread(self.db.ensure_recipes_schema)
        self._recipes_schema_ready = ready
        if not ready:
            logger.warning("Recipe schema was not created; recipe persistence may fail")
        return ready

    @staticmethod
    def create_panel_embed() -> discord.Embed:
        """Create the pinned recipe control panel embed."""
        embed = discord.Embed(
            title="Kitchen Counter",
            description="Drop in recipe links, videos, or notes. A clean recipe name is helpful, but optional.",
            color=discord.Color.green(),
        )
        embed.add_field(
            name="How It Saves",
            value="Recipes are read automatically from YouTube, TikTok, Facebook, and recipe sites. Saved recipes can be viewed, edited, or removed later.",
            inline=False,
        )
        embed.set_footer(text="Pin this message in #recipes so it is easy to find.")
        return embed

    @app_commands.command(
        name="recipe-panel",
        description="Post the button panel for adding recipes"
    )
    @app_commands.describe(pin="Try to pin the panel after posting it")
    async def recipe_panel(self, interaction: discord.Interaction, pin: bool = True):
        """Post a persistent button panel for the recipe channel."""
        try:
            await interaction.response.send_message(
                embed=self.create_panel_embed(),
                view=RecipePanelView(self),
            )
            message = await interaction.original_response()
        except discord.NotFound:
            logger.warning("Recipe panel interaction expired before response")
            return

        if pin:
            try:
                await message.pin(reason="Recipe panel")
            except discord.Forbidden:
                await interaction.followup.send(
                    "I posted the recipe panel, but I do not have permission to pin it.",
                    ephemeral=True,
                )
            except discord.HTTPException as exc:
                logger.warning(f"Failed to pin recipe panel: {exc}")

    @recipe.command(
        name="add",
        description="Add a recipe idea with an optional title and source link"
    )
    @app_commands.describe(
        url="Optional YouTube, TikTok, Facebook, or recipe link",
        title="Optional clean recipe name, e.g. Marry Me Chicken",
        notes="Optional notes, ingredients, or context"
    )
    async def add_recipe(
        self,
        interaction: discord.Interaction,
        url: str | None = None,
        title: str | None = None,
        notes: str | None = None,
    ):
        if not await _safe_defer(interaction, thinking=True, context="/recipe add"):
            return
        await self.handle_recipe_submission(interaction, title=title, url=url, notes=notes)

    async def _load_page(self, page: int, query: str | None, sort: str) -> tuple:
        """Return (total, recipes, page, total_pages), clamping page to the valid range."""
        page = max(page, 1)
        while True:
            total, recipes = await asyncio.to_thread(
                self.db.get_recipes, PAGE_SIZE, (page - 1) * PAGE_SIZE, query, sort
            )
            total_pages = max(1, (total + PAGE_SIZE - 1) // PAGE_SIZE)
            if page <= total_pages:
                return total, recipes, page, total_pages
            page = total_pages

    async def _build_recipe_list(self, page: int, query: str | None, sort: str, ephemeral: bool) -> tuple:
        """Return the (embed, view) for one page of saved recipes."""
        total, recipes, page, total_pages = await self._load_page(page, query, sort)
        embed = _format_recipe_list_embed(recipes, total, page, query=query, sort=sort)
        view = RecipeListView(
            self,
            recipes,
            page=page,
            total_pages=total_pages,
            query=query,
            sort=sort,
            ephemeral=ephemeral,
        )
        return embed, view

    async def show_recipe_list(
        self,
        interaction: discord.Interaction,
        page: int = 1,
        query: str | None = None,
        sort: str = "oldest",
        ephemeral: bool = False,
    ):
        if not await self.ensure_recipes_ready():
            await interaction.followup.send(
                embed=EmbedFormatter.format_error("Recipe storage is unavailable right now."),
                ephemeral=True,
            )
            return
        embed, view = await self._build_recipe_list(page, query, sort, ephemeral)
        await interaction.followup.send(embed=embed, view=view, ephemeral=ephemeral)

    async def update_recipe_list_message(
        self,
        interaction: discord.Interaction,
        page: int = 1,
        query: str | None = None,
        sort: str = "oldest",
        ephemeral: bool = False,
    ):
        """Update an existing recipe list message after a pagination interaction."""
        if not await self.ensure_recipes_ready():
            await interaction.edit_original_response(
                embed=EmbedFormatter.format_error("Recipe storage is unavailable right now."),
                view=None,
            )
            return
        embed, view = await self._build_recipe_list(page, query, sort, ephemeral)
        await interaction.edit_original_response(embed=embed, view=view)

    async def show_recipe_remove_list(
        self,
        interaction: discord.Interaction,
        page: int = 1,
        sort: str = "oldest",
        edit: bool = False,
    ):
        """Show a selectable list of recipes to remove."""
        if not await self.ensure_recipes_ready():
            embed = EmbedFormatter.format_error("Recipe storage is unavailable right now.")
            if edit:
                await interaction.edit_original_response(embed=embed, view=None)
            else:
                await interaction.followup.send(embed=embed, ephemeral=True)
            return

        total, recipes, page, total_pages = await self._load_page(page, None, sort)

        embed = discord.Embed(
            title="Remove Recipe",
            color=discord.Color.red(),
            description=f"Choose a recipe to remove • Page {page} • {total} saved recipe{'s' if total != 1 else ''}",
        )
        for index, recipe in enumerate(recipes):
            embed.add_field(
                name=f"{_display_index(page, index)}. {recipe['title']}"[:256],
                value=_recipe_status_label(recipe.get("status")),
                inline=False,
            )

        view = RecipeRemoveView(self, recipes, page=page, total_pages=total_pages, sort=sort)
        if edit:
            await interaction.edit_original_response(embed=embed, view=view)
        else:
            await interaction.followup.send(embed=embed, view=view, ephemeral=True)

    @recipe.command(
        name="list",
        description="View saved recipes"
    )
    @app_commands.describe(
        page="Page number",
        query="Optional title/notes search",
        sort="Sort order"
    )
    @app_commands.choices(sort=[
        app_commands.Choice(name="Oldest first", value="oldest"),
        app_commands.Choice(name="Newest first", value="newest"),
        app_commands.Choice(name="Title A-Z", value="title_asc"),
        app_commands.Choice(name="Title Z-A", value="title_desc"),
        app_commands.Choice(name="Recently updated", value="updated"),
    ])
    async def list_recipes(
        self,
        interaction: discord.Interaction,
        page: int = 1,
        query: str | None = None,
        sort: app_commands.Choice[str] | None = None,
    ):
        if not await _safe_defer(interaction, thinking=True, context="/recipe list"):
            return
        await self.show_recipe_list(
            interaction,
            page=page,
            query=query,
            sort=sort.value if sort else "oldest",
        )

    @recipe.command(
        name="view",
        description="View one saved recipe by ID"
    )
    @app_commands.describe(recipe_id="Recipe ID from /recipe list")
    async def view_recipe(self, interaction: discord.Interaction, recipe_id: int):
        if not await _safe_defer(interaction, thinking=True, context="/recipe view"):
            return
        if not await self.ensure_recipes_ready():
            await interaction.followup.send(
                embed=EmbedFormatter.format_error("Recipe storage is unavailable right now."),
                ephemeral=True,
            )
            return
        recipe = await asyncio.to_thread(self.db.get_recipe, recipe_id)
        if not recipe:
            await interaction.followup.send(
                embed=EmbedFormatter.format_error(f"No saved recipe found for ID `{recipe_id}`."),
                ephemeral=True,
            )
            return
        await interaction.followup.send(**_saved_recipe_message(recipe))

    @recipe.command(
        name="edit",
        description="Edit a saved recipe's title, notes, or status"
    )
    @app_commands.describe(
        recipe_id="Recipe ID from /recipe list",
        title="Optional new title",
        notes="Optional replacement notes",
        status="Optional status"
    )
    @app_commands.choices(status=[
        app_commands.Choice(name="Complete recipe", value="complete_recipe"),
        app_commands.Choice(name="Partial recipe", value="partial_recipe"),
        app_commands.Choice(name="Video idea", value="video_only"),
        app_commands.Choice(name="Idea saved", value="idea_saved"),
        app_commands.Choice(name="Needs review", value="needs_review"),
    ])
    async def edit_recipe(
        self,
        interaction: discord.Interaction,
        recipe_id: int,
        title: str | None = None,
        notes: str | None = None,
        status: app_commands.Choice[str] | None = None,
    ):
        if not await _safe_defer(interaction, thinking=True, context="/recipe edit"):
            return
        if not await self.ensure_recipes_ready():
            await interaction.followup.send(
                embed=EmbedFormatter.format_error("Recipe storage is unavailable right now."),
                ephemeral=True,
            )
            return
        clean_title = title.strip() if title else None
        clean_notes = notes.strip() if notes is not None else None
        status_value = status.value if status else None

        if not clean_title and notes is None and not status_value:
            await interaction.followup.send(
                embed=EmbedFormatter.format_error("Provide a title, notes, or status to update."),
                ephemeral=True,
            )
            return

        updated = await asyncio.to_thread(
            self.db.update_recipe,
            recipe_id,
            title=clean_title,
            notes=clean_notes,
            status=status_value,
        )
        if not updated:
            await interaction.followup.send(
                embed=EmbedFormatter.format_error(f"No saved recipe found for ID `{recipe_id}`."),
                ephemeral=True,
            )
            return

        recipe = await asyncio.to_thread(self.db.get_recipe, recipe_id)
        message = _saved_recipe_message(recipe)
        message["embed"].add_field(name="Updated", value="Recipe changes saved.", inline=False)
        await interaction.followup.send(**message)

    @recipe.command(
        name="remove",
        description="Remove a saved recipe by ID"
    )
    @app_commands.describe(recipe_id="Recipe ID from /recipe list")
    async def remove_recipe(self, interaction: discord.Interaction, recipe_id: int):
        if not await _safe_defer(interaction, thinking=True, context="/recipe remove"):
            return
        await self.remove_recipe_by_id(interaction, recipe_id)

    async def remove_recipe_by_id(
        self,
        interaction: discord.Interaction,
        recipe_id: int,
        ephemeral: bool = False,
    ):
        """Remove a recipe after the interaction has already been acknowledged."""
        if not await self.ensure_recipes_ready():
            await interaction.followup.send(
                embed=EmbedFormatter.format_error("Recipe storage is unavailable right now."),
                ephemeral=True,
            )
            return
        recipe = await asyncio.to_thread(self.db.get_recipe, recipe_id)
        recipe_title = recipe["title"] if recipe else f"recipe #{recipe_id}"
        removed = await asyncio.to_thread(self.db.remove_recipe, recipe_id)
        if not removed:
            await interaction.followup.send(
                embed=EmbedFormatter.format_error(f"No saved recipe found for ID `{recipe_id}`."),
                ephemeral=True,
            )
            return
        await interaction.followup.send(
            embed=EmbedFormatter.format_info("Recipe Removed", f"Removed **{recipe_title}**."),
            ephemeral=ephemeral,
        )

    async def _save_and_reply(
        self, interaction: discord.Interaction, payload: dict, warnings: list, text: str | None = None
    ):
        """Save a recipe and show the saved version, or explain why it was not saved."""
        result = await asyncio.to_thread(self.db.add_recipe, payload)
        if not result.get("success"):
            if result.get("duplicate_id"):
                existing = await asyncio.to_thread(self.db.get_recipe, result["duplicate_id"])
                if text and existing and _is_incomplete(existing):
                    await _add_text_and_reply(interaction, result["duplicate_id"], text)
                    return
                embed = EmbedFormatter.format_info(
                    "Already Saved",
                    f"That source link is already saved as recipe `#{result['duplicate_id']}`. "
                    f"Use `/recipe view {result['duplicate_id']}` to open it.",
                )
            else:
                embed = EmbedFormatter.format_error(
                    f"Could not save recipe: {result.get('error', 'unknown error')[:120]}"
                )
            await interaction.followup.send(embed=embed, ephemeral=True)
            return

        recipe = await asyncio.to_thread(self.db.get_recipe, result["recipe_id"])
        message = _saved_recipe_message(recipe)
        embed = message["embed"]
        if warnings:
            embed.add_field(
                name="Extraction",
                value=EmbedFormatter.truncate("\n".join(warnings[:2])),
                inline=False,
            )
        embed.add_field(
            name="Saved",
            value=f"Use `/recipe view {recipe['recipe_id']}` to open it later.",
            inline=False,
        )
        await interaction.followup.send(**message)

    async def handle_recipe_submission(
        self,
        interaction: discord.Interaction,
        title: str | None = None,
        url: str | None = None,
        notes: str | None = None,
        text: str | None = None,
    ):
        """Process a recipe submission from either slash commands or modal input."""
        clean_title = title.strip() if title else None
        clean_url = url.strip() if url else None
        clean_notes = notes.strip() if notes else None

        if clean_title and len(clean_title) < 2:
            await interaction.followup.send(
                embed=EmbedFormatter.format_error("Recipe title must be at least 2 characters."),
                ephemeral=True,
            )
            return

        if not clean_title and not clean_url and not clean_notes and not text:
            await interaction.followup.send(
                embed=EmbedFormatter.format_error("Add a recipe name, link, text, or note so I have something to save."),
                ephemeral=True,
            )
            return

        try:
            if not await self.ensure_recipes_ready():
                await interaction.followup.send(
                    embed=EmbedFormatter.format_error("Recipe storage is unavailable right now."),
                    ephemeral=True,
                )
                return

            added_by = interaction.user.display_name
            warnings = []
            if clean_url and _is_youtube_url(clean_url):
                extraction = await asyncio.to_thread(
                    extract_youtube_recipe, clean_url, recipe_title=clean_title
                )
                payload = _recipe_from_extraction(extraction, added_by=added_by, notes=clean_notes)
            elif clean_url and (platform := social_platform(clean_url)):
                extraction = await asyncio.to_thread(
                    extract_social_recipe, clean_url, recipe_title=clean_title
                )
                payload = _recipe_from_extraction(
                    extraction, added_by=added_by, notes=clean_notes, source_type=platform
                )
                warnings = extraction.warnings
            elif clean_url and clean_url.lower().startswith(("http://", "https://")):
                extraction = await asyncio.to_thread(
                    extract_recipe_site, clean_url, recipe_title=clean_title
                )
                payload = _recipe_from_extraction(
                    extraction, added_by=added_by, notes=clean_notes, source_type="website"
                )
                warnings = extraction.warnings
            else:
                payload = _manual_recipe_payload(
                    clean_title or "Recipe idea", added_by=added_by, url=clean_url, notes=clean_notes
                )

            if text:
                payload.update(_merge_pasted_text(payload, text))
                warnings = []
            await self._save_and_reply(interaction, payload, warnings, text)

        except ValueError as exc:
            await interaction.followup.send(
                embed=EmbedFormatter.format_error(str(exc)),
                ephemeral=True,
            )
        except Exception as exc:
            logger.exception("Error adding recipe")
            await interaction.followup.send(
                embed=EmbedFormatter.format_error(f"Recipe extraction failed: {str(exc)[:100]}"),
                ephemeral=True,
            )

    @recipe.command(
        name="inspect-youtube",
        description="Preview what the bot can extract from a YouTube recipe video"
    )
    @app_commands.describe(
        url="YouTube URL to inspect",
        title="Optional clean recipe title to use instead of the video title"
    )
    async def inspect_youtube(
        self,
        interaction: discord.Interaction,
        url: str,
        title: str | None = None,
    ):
        if not await _safe_defer(
            interaction,
            ephemeral=True,
            thinking=True,
            context="/recipe inspect-youtube",
        ):
            return

        try:
            extraction = await asyncio.to_thread(
                extract_youtube_recipe,
                url,
                recipe_title=title.strip() if title else None,
            )
            embed = _format_recipe_extraction_embed(extraction, interaction.user)
            await interaction.followup.send(embed=embed, ephemeral=True)
        except Exception as exc:
            logger.exception("Error inspecting YouTube recipe")
            await interaction.followup.send(
                embed=EmbedFormatter.format_error(f"YouTube inspection failed: {str(exc)[:100]}"),
                ephemeral=True,
            )


async def setup(bot: commands.Bot):
    """Load the recipe commands cog."""
    await bot.add_cog(RecipeCommandsCog(bot))
