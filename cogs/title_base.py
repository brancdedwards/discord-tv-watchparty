"""
Shared list and scrape behaviour for the TV and movie cogs.
"""
import asyncio
import logging

import discord
from discord import app_commands
from discord.ext import commands

from config import AUTHORIZED_SCRAPERS, USERS
from utils.db_bridge import DatabaseBridge
from utils.embed_formatter import EmbedFormatter
from utils.imdb_scraper_bridge import ScraperBridge
from views.scrape_buttons import PaginationView

logger = logging.getLogger(__name__)

PAGE_SIZE = 10


def brandon_only(noun: str):
    """Command check that only lets Brandon through."""
    async def predicate(interaction: discord.Interaction) -> bool:
        if USERS.get(interaction.user.id) == "Brandon":
            return True
        await interaction.response.send_message(
            embed=EmbedFormatter.format_error(
                f"❌ Only Brandon can scrape {noun}. Use `/wishlist` to suggest {noun} instead!"
            ),
            ephemeral=True
        )
        return False

    return app_commands.check(predicate)


class TitleCommandsBase(commands.Cog):
    """Base for cogs that list and scrape one kind of title."""

    content_type: str  # value stored in titles.title_type
    noun: str  # plural, e.g. "movies"
    list_title: str
    list_empty: str
    list_footer: str
    list_color: discord.Color
    scrape_details: str

    def __init__(self, bot: commands.Bot):
        self.bot = bot
        self.db = DatabaseBridge()

    @staticmethod
    def format_list_item(item: dict) -> str:
        """Text shown under each title in the list."""
        return f"⭐ {item['rating']}" if item.get("rating") else "⭐ Not rated"

    async def send_title_page(self, interaction: discord.Interaction, sort: str, page: int):
        """Send one page of titles. The interaction must already be deferred."""
        try:
            page = max(page, 1)
            offset = (page - 1) * PAGE_SIZE
            total, items = await asyncio.to_thread(
                self.db.get_all_titles,
                content_type=self.content_type,
                limit=PAGE_SIZE,
                offset=offset,
                sort_by=sort
            )
            if not items:
                await interaction.followup.send(
                    embed=EmbedFormatter.format_error(self.list_empty),
                    ephemeral=True
                )
                return

            total_pages = (total + PAGE_SIZE - 1) // PAGE_SIZE
            embed = discord.Embed(
                title=self.list_title,
                color=self.list_color,
                description=f"Page {page}/{total_pages} • Sorted by {sort} • Total: {total} {self.noun}"
            )
            for number, item in enumerate(items, offset + 1):
                embed.add_field(
                    name=f"{number}. {item.get('title', 'Unknown')}",
                    value=self.format_list_item(item),
                    inline=False
                )
            embed.set_footer(text=self.list_footer)

            async def change_page(button_interaction: discord.Interaction, new_offset: int):
                await button_interaction.response.defer()
                await self.send_title_page(button_interaction, sort, new_offset // PAGE_SIZE + 1)

            view = PaginationView(change_page, total, PAGE_SIZE, offset)
            await interaction.followup.send(embed=embed, view=view)

        except Exception as e:
            logger.exception(f"Error listing {self.noun}")
            await interaction.followup.send(
                embed=EmbedFormatter.format_error(f"Error: {str(e)[:100]}"),
                ephemeral=True
            )

    async def check_authorized(self, interaction: discord.Interaction) -> bool:
        """Tell the user and return False if they may not trigger scrapes."""
        if not AUTHORIZED_SCRAPERS or interaction.user.id in AUTHORIZED_SCRAPERS:
            return True
        await interaction.followup.send(
            embed=EmbedFormatter.format_error("You are not authorized to trigger scrapes."),
            ephemeral=True
        )
        return False

    def _load_summary(self, imdb_id: str):
        """Return (series_data, embed) for a scraped title, or (None, None). Blocking."""
        series_data = self.db.get_series_by_imdb_id(imdb_id)
        if not series_data:
            return None, None
        genres = self.db.get_genres(imdb_id)
        seasons = self.db.get_episode_ratings_by_season(imdb_id)  # empty for movies
        return series_data, EmbedFormatter.format_series_summary(series_data, seasons, genres)

    async def get_existing_summary(self, imdb_id: str):
        """Return the summary embed if the title was already scraped, else None."""
        if not await asyncio.to_thread(self.db.title_exists, imdb_id):
            return None
        _, embed = await asyncio.to_thread(self._load_summary, imdb_id)
        return embed

    async def _update_queue(self, queue_id, **changes):
        if queue_id is not None:
            await asyncio.to_thread(self.db.update_queue_item, queue_id, **changes)

    async def run_scrape(self, interaction: discord.Interaction, imdb_id: str, label: str, queue_id: int = None):
        """Scrape a title, reporting progress in one message and in the queue."""
        logger.info(f"Starting scrape for {imdb_id}")
        message = await interaction.followup.send(
            embed=EmbedFormatter.format_scraping_status(label, "starting")
        )

        # The queue is always updated before Discord, so a failed edit can't leave it stuck
        await self._update_queue(queue_id, status="in_progress")

        spawned = await ScraperBridge.scrape_show(imdb_id, self.content_type)
        if not spawned.get("success"):
            error_msg = spawned.get("error", "Unknown error")
            logger.error(f"Failed to spawn scraper: {error_msg}")
            await self._update_queue(queue_id, status="failed", error_message=error_msg)
            await message.edit(embed=EmbedFormatter.format_error(f"Failed to start scrape: {error_msg}"))
            return

        await message.edit(
            embed=EmbedFormatter.format_scraping_status(label, "in_progress", self.scrape_details)
        )
        result = await ScraperBridge.wait_for_scrape(spawned["process"])

        series_data = embed = None
        if result["success"]:
            series_data, embed = await asyncio.to_thread(self._load_summary, imdb_id)

        if series_data:
            await self._update_queue(queue_id, status="completed")
            if series_data.get("rating"):
                await asyncio.to_thread(self.db.update_wishlist_rating, imdb_id, series_data["rating"])
        else:
            if result["success"]:
                error_msg = "Scrape completed but data not found"
            else:
                error_msg = result.get("error") or f"Scraper failed with return code {result['returncode']}"
            logger.error(f"Scrape of {imdb_id} failed: {error_msg}\n{result.get('stderr', '')[-2000:]}")
            await self._update_queue(queue_id, status="failed", error_message=error_msg)
            embed = EmbedFormatter.format_error(error_msg)

        await ScraperBridge.edit_status(interaction, message, embed)
