"""Pasting recipe text, for links the bot cannot read."""
import os
import unittest
from datetime import timedelta
from unittest.mock import AsyncMock, MagicMock, patch

os.environ.setdefault("DISCORD_TOKEN", "test")

import discord

from cogs import recipe_commands as rc
from utils.social_recipe_extractor import parse_caption

TEXT = "Garlic Pasta\nIngredients:\n- 1 lb pasta\n- 4 cloves garlic\nInstructions:\n1. Boil the pasta\n2. Fry the garlic"
SITE_TEXT = "Ingredients\n1 cup flour\n2 eggs\nDirections\nStep 1\nMix the flour and eggs together.\nStep 2\nBake for 20 minutes."
SHARE_LINK = "https://www.facebook.com/share/v/abc/"


def fake_interaction():
    interaction = MagicMock()
    interaction.followup.send = AsyncMock()
    interaction.response.is_done.return_value = False
    interaction.created_at = discord.utils.utcnow()
    return interaction


class ParseTests(unittest.TestCase):
    def test_each_part_keeps_its_own_ingredients(self):
        ingredients, steps = parse_caption(
            "Dough\n- 500 gr flour\n- 5 eggs\n- Salt\n1. Mix it well\n2. Rest the dough\n"
            "Filling\n- 500 gr ricotta\n- Pepper\n1. Mix all the filling"
        )
        self.assertEqual(ingredients, ["500 gr flour", "5 eggs", "Salt", "500 gr ricotta", "Pepper"])
        self.assertEqual(steps, ["Mix it well", "Rest the dough", "Mix all the filling"])

    def test_bulleted_steps_stay_steps(self):
        _, steps = parse_caption("Ingredients:\n- 2 eggs\nSteps:\n- Beat the eggs\n- 5 minutes in the pan")
        self.assertEqual(steps, ["Beat the eggs", "5 minutes in the pan"])

    def test_text_copied_from_a_recipe_site(self):
        changes = rc._merge_pasted_text({"title": "Cake"}, SITE_TEXT)
        self.assertEqual(changes["ingredients"], ["1 cup flour", "2 eggs"])
        self.assertEqual(changes["instructions"], ["Mix the flour and eggs together.", "Bake for 20 minutes."])
        self.assertNotIn("title", changes)


class PasteTests(unittest.IsolatedAsyncioTestCase):
    def test_other_text_is_kept_in_the_notes(self):
        changes = rc._merge_pasted_text({"notes": "from mom"}, "looks tasty")
        self.assertEqual(changes, {"notes": "from mom\n\nlooks tasty"})

    async def test_button_fills_in_a_saved_recipe(self):
        saved = {"recipe_id": 7, "title": "Recipe idea", "status": "idea_saved", "notes": "try soon"}
        interaction = fake_interaction()
        with patch.object(rc.DatabaseBridge, "get_recipe", return_value=saved), \
                patch.object(rc.DatabaseBridge, "update_recipe", return_value=True) as update:
            await rc._add_text_and_reply(interaction, 7, TEXT)
        changes = update.call_args.kwargs
        self.assertEqual((changes["title"], changes["status"]), ("Garlic Pasta", "complete_recipe"))
        self.assertNotIn("notes", changes)
        self.assertNotIn("view", interaction.followup.send.await_args.kwargs)

    async def submit(self, add_result):
        cog = rc.RecipeCommandsCog(MagicMock())
        cog.db = MagicMock()
        cog.db.add_recipe.return_value = add_result
        cog.db.get_recipe.return_value = {"recipe_id": 3, "title": "Pasta", "status": "video_only"}
        with patch("utils.social_recipe_extractor.fetch_page", side_effect=rc.discord.DiscordException), \
                patch.object(rc, "_add_text_and_reply", new=AsyncMock()) as add_text:
            await cog.handle_recipe_submission(fake_interaction(), url=SHARE_LINK, text=TEXT)
        return cog.db.add_recipe.call_args.args[0], add_text

    async def test_form_combines_unreadable_link_and_text(self):
        payload, _ = await self.submit({"success": True, "recipe_id": 3})
        self.assertEqual(payload["source_url"], SHARE_LINK)
        self.assertEqual((payload["title"], payload["status"]), ("Garlic Pasta", "complete_recipe"))
        self.assertEqual(len(payload["ingredients"]), 2)

    async def test_text_for_a_link_already_saved_is_not_lost(self):
        _, add_text = await self.submit({"success": False, "duplicate_id": 3})
        self.assertEqual(add_text.await_args.args[1:], (3, TEXT))


class MissedClickTests(unittest.IsolatedAsyncioTestCase):
    async def test_log_says_why(self):
        for age, code, expected in ((0.2, 10062, "another copy"), (0.2, 40060, "another copy"), (9, 10062, "too late")):
            interaction = fake_interaction()
            interaction.created_at -= timedelta(seconds=age)
            error = (discord.NotFound if code == 10062 else discord.HTTPException)(
                MagicMock(status=404), {"code": code, "message": ""}
            )
            interaction.response.defer = AsyncMock(side_effect=error)
            with self.assertLogs(rc.logger, "WARNING") as logs:
                self.assertFalse(await rc._safe_defer(interaction))
            self.assertIn(expected, logs.output[0])


if __name__ == "__main__":
    unittest.main()
