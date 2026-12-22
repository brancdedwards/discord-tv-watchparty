"""The "Show full recipe" button on saved recipes."""
import os
import re
import unittest
from unittest.mock import AsyncMock, MagicMock, patch

os.environ.setdefault("DISCORD_TOKEN", "test")

from cogs import recipe_commands as rc


def recipe(ingredients=2, steps=2, **extra):
    return {
        "recipe_id": 7,
        "title": "Soup",
        "status": "complete_recipe",
        "ingredients": [f"item {n}" for n in range(1, ingredients + 1)],
        "instructions": [f"do {n}" for n in range(1, steps + 1)],
        **extra,
    }


class FullRecipeTests(unittest.IsolatedAsyncioTestCase):
    async def test_button_only_when_cut_off(self):
        for saved, expected in (
            (recipe(12, 6), False),
            (recipe(13, 1), True),
            (recipe(1, 7), True),
            (recipe(instructions=["x" * 1100]), True),
            (recipe(notes="n" * 1100), True),
            (recipe(ingredients=0, steps=0), False),
        ):
            view = rc._saved_recipe_message(saved).get("view")
            labels = [item.item.label for item in view.children] if view else []
            self.assertEqual("Show full recipe" in labels, expected)
            self.assertEqual("Paste recipe text" in labels, rc._is_incomplete(saved))

    async def test_full_view_loses_nothing(self):
        saved = recipe(40, 30, notes="last note")
        saved["instructions"] = [f"{step} " + "word " * 60 for step in saved["instructions"]]
        embeds = rc._full_recipe_embeds(saved)
        text = "\n".join(embed.description for embed in embeds)
        self.assertGreater(len(embeds), 1)
        self.assertTrue(all(len(embed.description) <= 4096 for embed in embeds))
        for expected in ("- item 40", "30. do 30", "last note"):
            self.assertIn(expected, text)

    async def test_very_long_step_is_split(self):
        embeds = rc._full_recipe_embeds(recipe(instructions=["x" * 9000]))
        self.assertEqual(sum(embed.description.count("x") for embed in embeds), 9000)
        self.assertTrue(all(len(embed.description) <= 4096 for embed in embeds))

    async def test_click_after_restart(self):
        view = rc._saved_recipe_message(recipe(20))["view"]
        custom_id = view.to_components()[0]["components"][0]["custom_id"]
        match = re.fullmatch(rc.ShowFullRecipeButton.__discord_ui_compiled_template__, custom_id)
        button = await rc.ShowFullRecipeButton.from_custom_id(MagicMock(), MagicMock(), match)
        for found, expected in ((recipe(20), "- item 20"), (None, "removed")):
            interaction = MagicMock()
            interaction.response.is_done.return_value = False
            interaction.response.defer = AsyncMock()
            interaction.followup.send = AsyncMock()
            with patch.object(rc.DatabaseBridge, "get_recipe", return_value=found) as get_recipe:
                await button.callback(interaction)
            get_recipe.assert_called_once_with(7)
            sent = interaction.followup.send.await_args.kwargs
            self.assertTrue(sent["ephemeral"])
            self.assertIn(expected, sent["embed"].description)


if __name__ == "__main__":
    unittest.main()
