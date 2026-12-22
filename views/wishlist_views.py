"""
Buttons and modals for the watchparty wishlist.

Each view takes the WishlistCommandsCog as `cog` and calls back into it.
"""
import logging

import discord

logger = logging.getLogger(__name__)

CONTENT_TYPE_LABELS = {
    "all": "Movie or TV",
    "movie": "Movie",
    "tvSeries": "TV Show",
}


class SuggestTitleModal(discord.ui.Modal, title="Suggest something to watch"):
    """Modal for entering a movie or show title from the watchparty panel."""

    title_input = discord.ui.TextInput(
        label="Show or movie title",
        placeholder="The Bear, Arrival, Severance...",
        max_length=120
    )

    def __init__(self, cog, content_type: str = "all"):
        super().__init__()
        self.cog = cog
        self.content_type = content_type
        label = CONTENT_TYPE_LABELS.get(content_type, "Movie or TV")
        self.title_input.label = f"{label} title"

    async def on_submit(self, interaction: discord.Interaction):
        title = str(self.title_input.value).strip()
        logger.info(f"Watchparty modal submitted by {interaction.user}: {title}")
        try:
            await interaction.response.send_message(
                f"Searching {CONTENT_TYPE_LABELS.get(self.content_type, 'IMDb')} for **{title}**...",
                ephemeral=True
            )
            await self.cog.search_and_show_results(
                interaction,
                title,
                content_type=self.content_type,
                ephemeral=True
            )
        except Exception:
            logger.exception("Unhandled error in SuggestTitleModal.on_submit")
            if not interaction.response.is_done():
                await interaction.response.send_message(
                    "Something went wrong while searching. Brandon can check the bot logs.",
                    ephemeral=True
                )
            else:
                await interaction.followup.send(
                    "Something went wrong while searching. Brandon can check the bot logs.",
                    ephemeral=True
                )

    async def on_error(self, interaction: discord.Interaction, error: Exception):
        logger.error(
            "Discord UI error in SuggestTitleModal",
            exc_info=(type(error), error, error.__traceback__)
        )


class RemoveTitleModal(discord.ui.Modal, title="Remove from wishlist"):
    """Modal for entering a wishlist title to remove."""

    title_input = discord.ui.TextInput(
        label="Title to remove",
        placeholder="Type part of the title",
        max_length=120
    )

    def __init__(self, cog):
        super().__init__()
        self.cog = cog

    async def on_submit(self, interaction: discord.Interaction):
        title = str(self.title_input.value).strip()
        logger.info(f"Remove modal submitted by {interaction.user}: {title}")
        try:
            await interaction.response.send_message(
                f"Looking for **{title}** on the shared list...",
                ephemeral=True
            )
            await self.cog.remove_wishlist_by_title(interaction, title, ephemeral=True)
        except Exception:
            logger.exception("Unhandled error in RemoveTitleModal.on_submit")
            if not interaction.response.is_done():
                await interaction.response.send_message(
                    "Something went wrong while removing that idea. Brandon can check the bot logs.",
                    ephemeral=True
                )
            else:
                await interaction.followup.send(
                    "Something went wrong while removing that idea. Brandon can check the bot logs.",
                    ephemeral=True
                )

    async def on_error(self, interaction: discord.Interaction, error: Exception):
        logger.error(
            "Discord UI error in RemoveTitleModal",
            exc_info=(type(error), error, error.__traceback__)
        )


class WatchpartyPanelView(discord.ui.View):
    """Persistent button panel for non-technical watchparty use."""

    def __init__(self, cog):
        super().__init__(timeout=None)
        self.cog = cog

    @discord.ui.button(
        label="Suggest Movie",
        style=discord.ButtonStyle.primary,
        custom_id="watchparty_panel:suggest_movie"
    )
    async def suggest_movie_button(self, interaction: discord.Interaction, button: discord.ui.Button):
        await interaction.response.send_modal(SuggestTitleModal(self.cog, content_type="movie"))

    @discord.ui.button(
        label="Suggest TV",
        style=discord.ButtonStyle.primary,
        custom_id="watchparty_panel:suggest_tv"
    )
    async def suggest_tv_button(self, interaction: discord.Interaction, button: discord.ui.Button):
        await interaction.response.send_modal(SuggestTitleModal(self.cog, content_type="tvSeries"))

    @discord.ui.button(
        label="Suggest Anything",
        style=discord.ButtonStyle.secondary,
        custom_id="watchparty_panel:suggest_anything"
    )
    async def suggest_anything_button(self, interaction: discord.Interaction, button: discord.ui.Button):
        await interaction.response.send_modal(SuggestTitleModal(self.cog, content_type="all"))

    @discord.ui.button(
        label="See Wishlist",
        style=discord.ButtonStyle.secondary,
        custom_id="watchparty_panel:wishlist"
    )
    async def wishlist_button(self, interaction: discord.Interaction, button: discord.ui.Button):
        await interaction.response.defer(ephemeral=True, thinking=True)
        await self.cog._show_wishlist_page(interaction, page=1, ephemeral=True)

    @discord.ui.button(
        label="Pick Tonight",
        style=discord.ButtonStyle.secondary,
        custom_id="watchparty_panel:random"
    )
    async def random_button(self, interaction: discord.Interaction, button: discord.ui.Button):
        await interaction.response.defer(ephemeral=True, thinking=True)
        await self.cog.show_pick_tonight_options(interaction, ephemeral=True)

    @discord.ui.button(
        label="Remove Idea",
        style=discord.ButtonStyle.danger,
        custom_id="watchparty_panel:remove"
    )
    async def remove_button(self, interaction: discord.Interaction, button: discord.ui.Button):
        await interaction.response.send_modal(RemoveTitleModal(self.cog))


class LegacyWatchpartyPanelView(discord.ui.View):
    """Compatibility view for pinned panels posted before filters were added."""

    def __init__(self, cog):
        super().__init__(timeout=None)
        self.cog = cog

    @discord.ui.button(
        label="Suggest Something",
        style=discord.ButtonStyle.primary,
        custom_id="watchparty_panel:suggest"
    )
    async def legacy_suggest_button(self, interaction: discord.Interaction, button: discord.ui.Button):
        await interaction.response.send_modal(SuggestTitleModal(self.cog, content_type="all"))


class SearchAgainView(discord.ui.View):
    """Short-lived helper for trying another search with the same filter."""

    def __init__(self, cog, content_type: str = "all"):
        super().__init__(timeout=300)
        self.cog = cog
        self.content_type = content_type

    @discord.ui.button(label="Search Again", style=discord.ButtonStyle.secondary, row=1)
    async def search_again_button(self, interaction: discord.Interaction, button: discord.ui.Button):
        await interaction.response.send_modal(SuggestTitleModal(self.cog, content_type=self.content_type))


class WishlistPageView(discord.ui.View):
    """Actions shown under the shared wishlist."""

    def __init__(
        self,
        cog,
        page: int,
        total_pages: int,
        ephemeral: bool = False
    ):
        super().__init__(timeout=300)
        self.cog = cog
        self.page = page
        self.total_pages = total_pages
        self.ephemeral = ephemeral

        if page > 1:
            back_button = discord.ui.Button(label="Back", style=discord.ButtonStyle.secondary, row=0)
            back_button.callback = self._back
            self.add_item(back_button)

        if page < total_pages:
            more_button = discord.ui.Button(label="More Ideas", style=discord.ButtonStyle.secondary, row=0)
            more_button.callback = self._more
            self.add_item(more_button)

    async def _back(self, interaction: discord.Interaction):
        await interaction.response.defer(ephemeral=self.ephemeral)
        await self.cog._show_wishlist_page(interaction, page=self.page - 1, ephemeral=self.ephemeral)

    async def _more(self, interaction: discord.Interaction):
        await interaction.response.defer(ephemeral=self.ephemeral)
        await self.cog._show_wishlist_page(interaction, page=self.page + 1, ephemeral=self.ephemeral)

    @discord.ui.button(label="Pick Tonight", style=discord.ButtonStyle.primary, row=1)
    async def pick_random_button(self, interaction: discord.Interaction, button: discord.ui.Button):
        await interaction.response.defer(ephemeral=self.ephemeral)
        await self.cog.show_pick_tonight_options(interaction, ephemeral=self.ephemeral)

    @discord.ui.button(label="Remove Idea", style=discord.ButtonStyle.danger, row=1)
    async def remove_idea_button(self, interaction: discord.Interaction, button: discord.ui.Button):
        await interaction.response.send_modal(RemoveTitleModal(self.cog))


class RandomPickView(discord.ui.View):
    """Actions shown under a random watchparty pick."""

    def __init__(
        self,
        cog,
        content_type: str = "all",
        genre: str = None,
        ephemeral: bool = False
    ):
        super().__init__(timeout=300)
        self.cog = cog
        self.content_type = content_type
        self.genre = genre
        self.ephemeral = ephemeral

    @discord.ui.button(label="Try Another", style=discord.ButtonStyle.secondary)
    async def try_another_button(self, interaction: discord.Interaction, button: discord.ui.Button):
        await interaction.response.defer(ephemeral=self.ephemeral)
        await self.cog.pick_tonight(
            interaction,
            content_type=self.content_type,
            genre=self.genre,
            ephemeral=self.ephemeral
        )

    @discord.ui.button(label="See Wishlist", style=discord.ButtonStyle.secondary)
    async def see_wishlist_button(self, interaction: discord.Interaction, button: discord.ui.Button):
        await interaction.response.defer(ephemeral=self.ephemeral)
        await self.cog._show_wishlist_page(interaction, page=1, ephemeral=self.ephemeral)

    @discord.ui.button(label="Change Filters", style=discord.ButtonStyle.secondary)
    async def change_filters_button(self, interaction: discord.Interaction, button: discord.ui.Button):
        await interaction.response.defer(ephemeral=self.ephemeral)
        await self.cog.show_pick_tonight_options(interaction, ephemeral=self.ephemeral)


class PickTonightTypeView(discord.ui.View):
    """First step in the Pick Tonight workflow."""

    def __init__(self, cog, ephemeral: bool = False):
        super().__init__(timeout=300)
        self.cog = cog
        self.ephemeral = ephemeral

    @discord.ui.button(label="Movies", style=discord.ButtonStyle.primary)
    async def movies_button(self, interaction: discord.Interaction, button: discord.ui.Button):
        await interaction.response.defer(ephemeral=self.ephemeral)
        await self.cog.show_pick_genre_options(interaction, content_type="movie", ephemeral=self.ephemeral)

    @discord.ui.button(label="TV Shows", style=discord.ButtonStyle.primary)
    async def tv_button(self, interaction: discord.Interaction, button: discord.ui.Button):
        await interaction.response.defer(ephemeral=self.ephemeral)
        await self.cog.show_pick_genre_options(interaction, content_type="tvSeries", ephemeral=self.ephemeral)

    @discord.ui.button(label="Anything", style=discord.ButtonStyle.secondary)
    async def anything_button(self, interaction: discord.Interaction, button: discord.ui.Button):
        await interaction.response.defer(ephemeral=self.ephemeral)
        await self.cog.show_pick_genre_options(interaction, content_type="all", ephemeral=self.ephemeral)


class PickTonightGenreView(discord.ui.View):
    """Second step in the Pick Tonight workflow."""

    def __init__(
        self,
        cog,
        content_type: str,
        genres: list,
        ephemeral: bool = False
    ):
        super().__init__(timeout=300)
        self.cog = cog
        self.content_type = content_type
        self.ephemeral = ephemeral

        surprise_button = discord.ui.Button(label="Surprise Me", style=discord.ButtonStyle.primary, row=0)
        surprise_button.callback = self._surprise
        self.add_item(surprise_button)

        for index, genre in enumerate(genres[:4]):
            button = discord.ui.Button(label=genre[:80], style=discord.ButtonStyle.secondary, row=0)
            button.callback = self._genre_callback(genre)
            self.add_item(button)

        back_button = discord.ui.Button(label="Back", style=discord.ButtonStyle.secondary, row=1)
        back_button.callback = self._back
        self.add_item(back_button)

    async def _surprise(self, interaction: discord.Interaction):
        await interaction.response.defer(ephemeral=self.ephemeral)
        await self.cog.pick_tonight(
            interaction,
            content_type=self.content_type,
            genre=None,
            ephemeral=self.ephemeral
        )

    def _genre_callback(self, genre: str):
        async def callback(interaction: discord.Interaction):
            await interaction.response.defer(ephemeral=self.ephemeral)
            await self.cog.pick_tonight(
                interaction,
                content_type=self.content_type,
                genre=genre,
                ephemeral=self.ephemeral
            )

        return callback

    async def _back(self, interaction: discord.Interaction):
        await interaction.response.defer(ephemeral=self.ephemeral)
        await self.cog.show_pick_tonight_options(interaction, ephemeral=self.ephemeral)


class SearchResultsView(discord.ui.View):
    """Add buttons and paging shown under IMDb search results."""

    def __init__(
        self,
        cog,
        title: str,
        results: list,
        page: int,
        total_pages: int,
        entries: list,
        content_type: str = "all",
        ephemeral: bool = False
    ):
        """entries holds a (label, result, already_added) tuple per result on this page."""
        super().__init__(timeout=300)
        self.cog = cog
        self.title = title
        self.results = results
        self.page = page
        self.content_type = content_type
        self.ephemeral = ephemeral

        for label, result, already_added in entries:
            style = discord.ButtonStyle.secondary if already_added else discord.ButtonStyle.primary
            button = discord.ui.Button(label=label, style=style, disabled=already_added, row=0)
            button.callback = self._add_callback(result)
            self.add_item(button)

        if page > 1:
            self._add_nav_button("Back", self._back)
        if page < total_pages:
            self._add_nav_button("More Results", self._more)
        self._add_nav_button("Search Again", self._search_again)

    def _add_nav_button(self, label: str, callback):
        button = discord.ui.Button(label=label, style=discord.ButtonStyle.secondary, row=1)
        button.callback = callback
        self.add_item(button)

    def _add_callback(self, result: dict):
        async def callback(interaction: discord.Interaction):
            await interaction.response.defer(ephemeral=self.ephemeral)
            await self.cog.add_search_result(interaction, result, ephemeral=self.ephemeral)

        return callback

    async def _change_page(self, interaction: discord.Interaction, page: int):
        await interaction.response.defer(ephemeral=self.ephemeral)
        await self.cog.show_search_results(
            interaction,
            self.title,
            self.results,
            content_type=self.content_type,
            ephemeral=self.ephemeral,
            page=page
        )

    async def _back(self, interaction: discord.Interaction):
        await self._change_page(interaction, self.page - 1)

    async def _more(self, interaction: discord.Interaction):
        await self._change_page(interaction, self.page + 1)

    async def _search_again(self, interaction: discord.Interaction):
        await interaction.response.send_modal(SuggestTitleModal(self.cog, content_type=self.content_type))
