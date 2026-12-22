"""
Discord slash commands for movie suggestions and scraping.
"""
import asyncio
import logging

import discord
from discord import app_commands
from discord.ext import commands

from cogs.title_base import TitleCommandsBase, brandon_only
from utils.embed_formatter import EmbedFormatter
from utils.imdb_search import search_imdb_graphql
from views.scrape_buttons import IMDbSelectionView

logger = logging.getLogger(__name__)


class MovieCommandsCog(TitleCommandsBase):
    """Cog for movie commands."""

    content_type = "movie"
    noun = "movies"
    list_title = "🎬 Movies in Database"
    list_empty = "No movies found in database"
    list_footer = "Use /scrape-movie to get full details"
    list_color = discord.Color.gold()
    scrape_details = "Fetching movie details and reviews... This may take 5-10 minutes."

    @app_commands.command(
        name="add-movie",
        description="Add a movie to the watchlist"
    )
    @app_commands.default_permissions(manage_guild=True)
    @app_commands.describe(title="Movie title to search for")
    async def add_movie(self, interaction: discord.Interaction, title: str):
        """
        Search for a movie and add it to watchlist.
        """
        await interaction.response.defer()

        try:
            logger.info(f"Searching for movie: {title}")

            # Search IMDb for movies
            results, _, _ = await asyncio.to_thread(
                search_imdb_graphql,
                title,
                content_type="movie",
                num_results=5
            )

            if not results:
                await interaction.followup.send(
                    embed=EmbedFormatter.format_error(f"No movies found matching '{title}'"),
                    ephemeral=True
                )
                return

            # Format search results
            embed = EmbedFormatter.format_imdb_search_results(results)

            # Create selection view
            async def selection_callback(interaction: discord.Interaction, selected: dict):
                imdb_id = selected.get("imdb_id")
                movie_title = selected.get("title")

                # Respond to selection
                confirm_embed = EmbedFormatter.format_info(
                    "Movie Added",
                    f"✅ **{movie_title}** added to suggestions!\n\n"
                    f"Use `/scrape-movie` with this ID to fetch details:\n`{imdb_id}`"
                )
                await interaction.followup.send(embed=confirm_embed)
                logger.info(f"User selected: {movie_title} ({imdb_id})")

            view = IMDbSelectionView(results, selection_callback)
            await interaction.followup.send(embed=embed, view=view)

        except Exception as e:
            logger.error(f"Error in add_movie: {e}")
            await interaction.followup.send(
                embed=EmbedFormatter.format_error(f"Error: {str(e)[:100]}"),
                ephemeral=True
            )

    @app_commands.command(
        name="scrape-movie",
        description="Scrape and get details for a movie"
    )
    @app_commands.default_permissions(manage_guild=True)
    @brandon_only("movies")
    @app_commands.describe(
        movie_id="IMDb ID (tt...) or movie title",
        skip_if_exists="Skip if already scraped (default: False)"
    )
    async def scrape_movie(
        self,
        interaction: discord.Interaction,
        movie_id: str,
        skip_if_exists: bool = False
    ):
        """
        Scrape a movie and return metadata.
        """
        await interaction.response.defer()

        if not await self.check_authorized(interaction):
            return

        try:
            logger.info(f"Movie scrape requested for: {movie_id} by {interaction.user}")

            # Already-scraped movies always return the stored data
            existing = await self.get_existing_summary(movie_id)
            if existing:
                logger.info(f"Movie {movie_id} already in database, returning cached data")
                await interaction.followup.send(embed=existing)
                return

            await self.run_scrape(interaction, movie_id, movie_id)

        except Exception as e:
            logger.error(f"Error in scrape_movie: {e}")
            error_embed = EmbedFormatter.format_error(f"Unexpected error: {str(e)[:100]}")
            await interaction.followup.send(embed=error_embed, ephemeral=True)

    @app_commands.command(
        name="list-movies",
        description="Browse all movies in the database"
    )
    @app_commands.default_permissions(manage_guild=True)
    @app_commands.describe(
        sort="Sort by: title, rating, or recent",
        page="Page number (1-based)"
    )
    async def list_movies(
        self,
        interaction: discord.Interaction,
        sort: str = "title",
        page: int = 1
    ):
        """
        List all movies in paginated format.
        """
        await interaction.response.defer()
        await self.send_title_page(interaction, sort, page)


async def setup(bot: commands.Bot):
    """Load the cog."""
    await bot.add_cog(MovieCommandsCog(bot))
    logger.info("MovieCommandsCog loaded")
