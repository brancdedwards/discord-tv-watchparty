"""Regression tests. Run with: python -m unittest discover tests"""
import asyncio
import os
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

os.environ.setdefault("DISCORD_TOKEN", "test")

import discord
import psycopg2

from cogs.movie_commands import MovieCommandsCog
from cogs.tv_commands import TVCommandsCog
from cogs.utilities import RandomShowView, UtilitiesCog
from cogs.wishlist_commands import WishlistCommandsCog
from utils.db_bridge import DatabaseBridge, DatabaseUnavailable
from utils.imdb_scraper_bridge import ScraperBridge
from views.scrape_buttons import IMDbSelectionView, PaginationView


def fake_interaction():
    interaction = MagicMock()
    interaction.response.defer = AsyncMock()
    interaction.followup.send = AsyncMock()
    return interaction


class DatabaseTests(unittest.TestCase):
    def test_outage_raises_instead_of_looking_empty(self):
        with patch("psycopg2.connect", side_effect=psycopg2.OperationalError("down")):
            for call in (DatabaseBridge.ping, DatabaseBridge.get_wishlist):
                with self.assertRaises(DatabaseUnavailable):
                    call()
            # Recipe commands rely on failure return values
            self.assertFalse(DatabaseBridge.ensure_recipes_schema())
            self.assertEqual(DatabaseBridge.get_recipes(), (0, []))

    def test_commits_and_closes_on_success(self):
        with patch("psycopg2.connect") as connect:
            connect.return_value.cursor.return_value.__enter__.return_value.rowcount = 1
            self.assertTrue(DatabaseBridge.remove_from_wishlist("tt1"))
        connect.return_value.commit.assert_called_once()
        connect.return_value.close.assert_called_once()

    def test_closes_without_commit_on_query_error(self):
        with patch("psycopg2.connect") as connect:
            connect.return_value.cursor.return_value.__enter__.return_value.execute.side_effect = psycopg2.Error("bad")
            connect.return_value.cursor.return_value.__exit__.return_value = False
            self.assertFalse(DatabaseBridge.remove_from_wishlist("tt1"))
        connect.return_value.commit.assert_not_called()
        connect.return_value.close.assert_called_once()


class ViewTests(unittest.IsolatedAsyncioTestCase):
    async def test_imdb_selection_button_works(self):
        callback = AsyncMock()
        view = IMDbSelectionView([{"title": "A"}, {"title": "B"}], callback)
        interaction = fake_interaction()
        await view.children[1].callback(interaction)
        callback.assert_awaited_once_with(interaction, {"title": "B"})

    async def test_random_show_try_another(self):
        cog = UtilitiesCog(MagicMock())
        cog.send_random_show = AsyncMock()
        interaction = fake_interaction()
        await RandomShowView(cog).try_another.callback(interaction)
        cog.send_random_show.assert_awaited_once_with(interaction)

    async def test_paging_buttons_disable_at_the_ends(self):
        first = PaginationView(None, 25, 10, 0)
        last = PaginationView(None, 25, 10, 20)
        self.assertEqual((first.previous_button.disabled, first.next_button.disabled), (True, False))
        self.assertEqual((last.previous_button.disabled, last.next_button.disabled), (False, True))

    async def test_lists_page_all_the_way_through(self):
        for cog_class, command in ((TVCommandsCog, "list_shows"), (MovieCommandsCog, "list_movies")):
            with self.subTest(command):
                cog = cog_class(MagicMock())
                cog.db = MagicMock()
                cog.db.get_all_titles.return_value = (25, [{"title": "A", "rating": 8}])
                interaction = fake_interaction()
                await getattr(cog_class, command).callback(cog, interaction)
                for _ in range(2):
                    view = interaction.followup.send.await_args.kwargs["view"]
                    await view.next_button.callback(interaction)
                offsets = [c.kwargs["offset"] for c in cog.db.get_all_titles.call_args_list]
                self.assertEqual(offsets, [0, 10, 20])


class ScrapeTests(unittest.IsolatedAsyncioTestCase):
    async def run_scrape(self, code, edit_error=None):
        """Run /scrape-show against a real subprocess and a fake database."""
        process = await asyncio.create_subprocess_exec(
            sys.executable, "-c", code,
            stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE,
        )
        cog = TVCommandsCog(MagicMock())
        cog.db = MagicMock()
        cog.db.get_pending_queue.return_value = [{"title": "Show", "queue_id": 7, "imdb_id": "tt1"}]
        cog.db.title_exists.return_value = False
        cog.db.get_series_by_imdb_id.return_value = {"title": "Show", "imdb_id": "tt1", "rating": 8.5}
        cog.db.get_genres.return_value = []
        cog.db.get_episode_ratings_by_season.return_value = {}
        interaction = fake_interaction()
        interaction.channel.get_partial_message.return_value.edit = AsyncMock()
        message = SimpleNamespace(id=1, edit=AsyncMock(side_effect=[None, edit_error]))
        interaction.followup.send.return_value = message
        spawn = AsyncMock(return_value={"success": True, "process": process})
        with patch.object(ScraperBridge, "scrape_show", spawn):
            await TVCommandsCog.scrape_show.callback(cog, interaction, "Show")
        return cog, interaction, message

    async def test_success_completes_queue_item(self):
        # Large output would deadlock a loop that never reads the pipes
        cog, _, message = await self.run_scrape("print('x' * 500_000)")
        cog.db.update_queue_item.assert_called_with(7, status="completed")
        cog.db.update_wishlist_rating.assert_called_once_with("tt1", 8.5)
        self.assertEqual(message.edit.await_args.kwargs["embed"].title, "Show")

    async def test_failure_marks_queue_item_failed(self):
        cog, _, _ = await self.run_scrape("raise SystemExit(3)")
        cog.db.update_queue_item.assert_called_with(
            7, status="failed", error_message="Scraper failed with return code 3"
        )

    async def test_expired_token_falls_back_to_channel(self):
        error = discord.HTTPException(MagicMock(status=401, reason="expired"), "expired")
        _, interaction, _ = await self.run_scrape("pass", edit_error=error)
        interaction.channel.get_partial_message.return_value.edit.assert_awaited_once()

    async def test_movie_scrape_shows_result(self):
        process = await asyncio.create_subprocess_exec(
            sys.executable, "-c", "pass",
            stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE,
        )
        cog = MovieCommandsCog(MagicMock())
        cog.db = MagicMock()
        cog.db.title_exists.return_value = False
        cog.db.get_series_by_imdb_id.return_value = {"title": "Film", "imdb_id": "tt2", "rating": 7}
        cog.db.get_episode_ratings_by_season.return_value = {}
        cog.db.get_genres.return_value = []
        interaction = fake_interaction()
        message = SimpleNamespace(id=1, edit=AsyncMock())
        interaction.followup.send.return_value = message
        with patch.object(ScraperBridge, "scrape_show", AsyncMock(return_value={"success": True, "process": process})):
            await MovieCommandsCog.scrape_movie.callback(cog, interaction, "tt2")
        self.assertEqual(message.edit.await_args.kwargs["embed"].title, "Film")

    async def test_scraper_runs_with_its_own_python_and_imports(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            (root / "imdb_scraper_project").mkdir()
            (root / "config.py").write_text("NAME = 'analyzer config'")
            (root / "imdb_scraper_project" / "run_scraper.py").write_text(
                "import sys, config; print(config.NAME, sys.argv[1:])"
            )
            self.assertEqual(ScraperBridge.get_python(root), sys.executable)
            with patch.object(ScraperBridge, "get_scraper_path", return_value=root):
                spawned = await ScraperBridge.scrape_show("tt1")
                result = await ScraperBridge.wait_for_scrape(spawned["process"])
            self.assertIn("analyzer config ['tt1', '--yes']", result["stdout"])

            (root / ".venv" / "bin").mkdir(parents=True)
            (root / ".venv" / "bin" / "python").touch()
            self.assertEqual(ScraperBridge.get_python(root), str(root / ".venv" / "bin" / "python"))


class WishlistTests(unittest.IsolatedAsyncioTestCase):
    async def test_double_click_adds_once(self):
        cog = WishlistCommandsCog(MagicMock())
        saved = set()
        cog.db = MagicMock()
        cog.db.wishlist_item_exists.side_effect = lambda imdb_id: imdb_id in saved
        cog.db.add_to_wishlist.side_effect = lambda imdb_id, *rest: saved.add(imdb_id) or True
        interaction = fake_interaction()
        await cog.show_search_results(interaction, "A", [{"imdb_id": "tt1", "title": "A", "type": "movie"}])
        button = interaction.followup.send.await_args.kwargs["view"].children[0]
        await asyncio.gather(button.callback(fake_interaction()), button.callback(fake_interaction()))
        cog.db.add_to_wishlist.assert_called_once()
        cog.db.add_to_queue.assert_called_once()


if __name__ == "__main__":
    unittest.main()
