"""
Discord slash commands for TV show suggestions and scraping.
"""
import asyncio
import logging

import discord
from discord import app_commands
from discord.ext import commands

from cogs.title_base import TitleCommandsBase, brandon_only
from utils.embed_formatter import EmbedFormatter
from utils.imdb_search import search_imdb_graphql

logger = logging.getLogger(__name__)


class TVCommandsCog(TitleCommandsBase):
    """Cog for TV show commands."""

    content_type = "tvSeries"
    noun = "shows"
    list_title = "📺 TV Shows in Database"
    list_empty = "No TV shows found in database"
    list_footer = "Use /scrape-show to add shows to your queue"
    list_color = discord.Color.blue()
    scrape_details = "This may take 5-15 minutes..."

    @staticmethod
    def format_list_item(item: dict) -> str:
        return f"{TitleCommandsBase.format_list_item(item)} • {item.get('seasons') or '?'} seasons"

    @app_commands.command(
        name="list-shows",
        description="Browse all TV shows in the database"
    )
    @app_commands.default_permissions(manage_guild=True)
    @app_commands.describe(
        sort="Sort by: title, rating, or recent",
        page="Page number (1-based)"
    )
    async def list_shows(
        self,
        interaction: discord.Interaction,
        sort: str = "title",
        page: int = 1
    ):
        """
        List all TV shows in paginated format.
        """
        await interaction.response.defer()
        await self.send_title_page(interaction, sort, page)

    @app_commands.command(
        name="add-show",
        description="Add a TV show to the watchlist queue"
    )
    @app_commands.default_permissions(manage_guild=True)
    @app_commands.describe(title="TV show title")
    async def add_show(self, interaction: discord.Interaction, title: str):
        """
        Add a TV show to the scrape queue.
        """
        await interaction.response.defer()

        try:
            logger.info(f"Adding show to queue: {title}")

            # Add to queue
            result = await asyncio.to_thread(self.db.add_to_queue, title, content_type="tv_series")

            if result.get("success"):
                embed = EmbedFormatter.format_info(
                    "Added to Queue",
                    f"✅ **{title}** added to watchlist!\n\n"
                    f"Use `/pending-shows` to see your queue\n"
                    f"or `/scrape-show {title}` to scrape it now!"
                )
                await interaction.followup.send(embed=embed)
                logger.info(f"Successfully added {title} to queue")
            else:
                error_msg = result.get("error", "Unknown error")
                await interaction.followup.send(
                    embed=EmbedFormatter.format_error(f"Failed to add show: {error_msg}"),
                    ephemeral=True
                )

        except Exception as e:
            logger.error(f"Error in add_show: {e}")
            await interaction.followup.send(
                embed=EmbedFormatter.format_error(f"Error: {str(e)[:100]}"),
                ephemeral=True
            )

    @app_commands.command(
        name="pending-shows",
        description="View shows in your watchlist queue"
    )
    @app_commands.default_permissions(manage_guild=True)
    async def pending_shows(self, interaction: discord.Interaction):
        """
        List pending shows in the scrape queue.
        """
        await interaction.response.defer()

        try:
            pending = await asyncio.to_thread(self.db.get_pending_queue, limit=10)

            if not pending:
                await interaction.followup.send(
                    embed=EmbedFormatter.format_info(
                        "Queue Empty",
                        "No pending shows. Use `/add-show` to add one!"
                    )
                )
                return

            embed = discord.Embed(
                title=f"📺 Watchlist Queue ({len(pending)})",
                color=discord.Color.blue()
            )

            for i, item in enumerate(pending, 1):
                title = item.get("title", "Unknown")
                added = item.get("added_at", "")
                embed.add_field(
                    name=f"{i}. {title}",
                    value=f"Added: {str(added)[:10]}\n"
                          f"Status: {item.get('status')}\n"
                          f"Use: `/scrape-show {title}`",
                    inline=False
                )

            await interaction.followup.send(embed=embed)

        except Exception as e:
            logger.error(f"Error in pending_shows: {e}")
            await interaction.followup.send(
                embed=EmbedFormatter.format_error(f"Error: {str(e)[:100]}"),
                ephemeral=True
            )

    @app_commands.command(
        name="scrape-show",
        description="Scrape a TV show from the queue"
    )
    @app_commands.default_permissions(manage_guild=True)
    @brandon_only("shows")
    @app_commands.describe(
        title="TV show title (from queue)",
        force="Force scrape even if already in database"
    )
    async def scrape_show(
        self,
        interaction: discord.Interaction,
        title: str,
        force: bool = False
    ):
        """
        Scrape a TV show from the queue.
        """
        await interaction.response.defer()

        if not await self.check_authorized(interaction):
            return

        try:
            logger.info(f"Scrape requested for: {title} by {interaction.user}")

            # Find in queue
            pending = await asyncio.to_thread(self.db.get_pending_queue, limit=100)
            queue_item = next((item for item in pending if item.get("title").lower() == title.lower()), None)

            if not queue_item:
                await interaction.followup.send(
                    embed=EmbedFormatter.format_error(f"'{title}' not found in queue. Use `/add-show` first!"),
                    ephemeral=True
                )
                return

            queue_id = queue_item.get("queue_id")
            imdb_id = queue_item.get("imdb_id")

            if not imdb_id:
                logger.info(f"Searching for {title}")
                try:
                    results, _, _ = await asyncio.to_thread(
                        search_imdb_graphql, title, content_type="tvSeries", num_results=1
                    )
                except Exception as e:
                    logger.warning(f"Search failed: {e}")
                    await interaction.followup.send(
                        embed=EmbedFormatter.format_error(f"Could not search for '{title}': {e}"),
                        ephemeral=True
                    )
                    return

                if not results:
                    await interaction.followup.send(
                        embed=EmbedFormatter.format_error(f"Could not find '{title}' on IMDb"),
                        ephemeral=True
                    )
                    return

                imdb_id = results[0].get("imdb_id")
                logger.info(f"Found IMDb ID: {imdb_id}")
                await asyncio.to_thread(self.db.update_queue_item, queue_id, imdb_id=imdb_id)

            existing = None if force else await self.get_existing_summary(imdb_id)
            if existing:
                await asyncio.to_thread(self.db.update_queue_item, queue_id, status="completed")
                await interaction.followup.send(embed=existing)
                logger.info(f"Show {imdb_id} already in database, marked complete")
                return

            await self.run_scrape(interaction, imdb_id, title, queue_id)

        except Exception as e:
            logger.error(f"Error in scrape_show: {e}")
            await interaction.followup.send(
                embed=EmbedFormatter.format_error(f"Unexpected error: {str(e)[:100]}"),
                ephemeral=True
            )


async def setup(bot: commands.Bot):
    """Load the cog."""
    await bot.add_cog(TVCommandsCog(bot))
    logger.info("TVCommandsCog loaded")
