"""
Discord button views for interactive scraping workflow.
"""
import discord
from discord.ui import View, Button


class IMDbSelectionView(View):
    """
    View with buttons for selecting from IMDb search results.
    Users click to select which show to scrape.
    """

    def __init__(self, results: list, callback, timeout: int = 300):
        """
        Initialize selection view.

        Args:
            results: List of search result dicts
            callback: Async callback function(interaction, selected_result)
            timeout: How long buttons are active (seconds)
        """
        super().__init__(timeout=timeout)
        self.results = results
        self.callback = callback
        self.selected = None

        # Create a button for each result (max 5)
        for i, result in enumerate(results[:5]):
            title = result.get("title", "Unknown")
            year = result.get("year", "")
            year_str = f" ({year})" if year else ""
            label = f"{i+1}. {title}{year_str}"[:80]  # Discord button label limit

            button = Button(
                label=label,
                style=discord.ButtonStyle.primary,
                custom_id=f"select_{i}"
            )
            button.callback = self._create_callback(i)
            self.add_item(button)

    def _create_callback(self, index: int):
        """Create callback for a specific button."""
        async def button_callback(interaction: discord.Interaction):
            await interaction.response.defer()
            self.selected = self.results[index]
            await self.callback(interaction, self.selected)
            self.stop()

        return button_callback


class PaginationView(View):
    """
    View for paginated list navigation.
    """

    def __init__(self, callback, total: int, page_size: int = 10, current_offset: int = 0, timeout: int = 300):
        """
        Initialize pagination view.

        Args:
            callback: Async callback function(interaction, offset)
            total: Total number of items
            page_size: Items per page
            current_offset: Current page offset (for multi-page navigation)
            timeout: How long buttons are active
        """
        super().__init__(timeout=timeout)
        self.callback = callback
        self.total = total
        self.page_size = page_size
        self.current_offset = current_offset
        self.previous_button.disabled = current_offset <= 0
        self.next_button.disabled = current_offset + page_size >= total

    @discord.ui.button(label="◀ Previous", style=discord.ButtonStyle.primary)
    async def previous_button(self, interaction: discord.Interaction, button: Button):
        """Go to previous page."""
        await self.callback(interaction, max(0, self.current_offset - self.page_size))

    @discord.ui.button(label="Next ▶", style=discord.ButtonStyle.primary)
    async def next_button(self, interaction: discord.Interaction, button: Button):
        """Go to next page."""
        await self.callback(interaction, self.current_offset + self.page_size)
