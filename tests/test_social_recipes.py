"""TikTok and Facebook caption import. No network: pages are faked."""
import html
import json
import os
import unittest
from unittest.mock import AsyncMock, MagicMock, patch

os.environ.setdefault("DISCORD_TOKEN", "test")

from cogs.recipe_commands import RecipeCommandsCog
from utils import social_recipe_extractor as social
from utils.recipe_site_extractor import FetchError, RecipeSiteExtraction, fetch_page


def tiktok_page(lines):
    item = {
        "id": "123",
        "desc": " ".join(lines),
        "contents": [{"desc": line} for line in lines],
        "author": {"uniqueId": "cook", "nickname": "The Cook"},
    }
    data = {"__DEFAULT_SCOPE__": {"webapp.video-detail": {"itemInfo": {"itemStruct": item}}}}
    return f'<script id="__UNIVERSAL_DATA_FOR_REHYDRATION__" type="application/json">{json.dumps(data)}</script>'


def facebook_page(caption, channel="Some Kitchen"):
    return f"<title>{html.escape(caption)} | {channel}</title>"


class PlatformTests(unittest.TestCase):
    def test_recognises_links(self):
        for url, expected in {
            "https://www.tiktok.com/t/abc/": "tiktok",
            "vm.tiktok.com/abc": "tiktok",
            "https://m.facebook.com/share/r/abc/": "facebook",
            "https://fb.watch/abc/": "facebook",
            "https://nottiktok.com/x": None,
            "https://example.com/?u=tiktok.com": None,
            "just some text": None,
        }.items():
            with self.subTest(url):
                self.assertEqual(social.social_platform(url), expected)


class CaptionTests(unittest.TestCase):
    def test_headings(self):
        ingredients, steps = social.parse_caption(
            "Pasta!\n\nIngredients (serves 2):\n- 200g pasta\nFor the sauce:\n1 cup cream\nSalt\n\n"
            "Method:\n1. Boil the pasta\n2.Add the cream\n#pasta #easy"
        )
        self.assertEqual(ingredients, ["200g pasta", "For the sauce:", "1 cup cream", "Salt"])
        self.assertEqual(steps, ["Boil the pasta", "Add the cream"])

    def test_prose_steps_without_a_heading(self):
        ingredients, steps = social.parse_caption(
            "Sprouts\nAll you need:\n• 1.5 lbs sprouts\n• honey\n\n"
            "Preheat the oven to 425F and cut all of your sprouts in half while you wait for it."
        )
        self.assertEqual(ingredients, ["1.5 lbs sprouts", "honey"])
        self.assertEqual(len(steps), 1)

    def test_single_line_caption(self):
        ingredients, steps = social.parse_caption(
            "Chicken for two Ingredients: 2 chicken breasts, 1 onion (red, diced), 10g butter "
            "Cooking Steps: 1. Slice the chicken in half 2. Fry it in the butter for 5 minutes"
        )
        self.assertEqual(ingredients, ["2 chicken breasts", "1 onion (red, diced)", "10g butter"])
        self.assertEqual(steps, ["Slice the chicken in half", "Fry it in the butter for 5 minutes"])

    def test_chatter_is_not_a_recipe(self):
        self.assertEqual(social.parse_caption("30-Min dinner!\nOnly 5 ingredients in 5 steps!\nFollow me"), ([], []))


class ExtractTests(unittest.TestCase):
    def test_tiktok_uses_line_breaks_and_one_address_per_video(self):
        page = tiktok_page(["Sprouts", "Ingredients:", "1 lb sprouts", "Steps:", "1. Roast on a cookie sheet"])
        with patch.object(social, "fetch_page", return_value=("https://www.tiktok.com/", page)):
            result = social.extract_social_recipe("https://www.tiktok.com/t/short/")
        self.assertEqual(result.url, "https://www.tiktok.com/@cook/video/123")
        self.assertEqual((result.recipe_status, result.channel), ("complete_recipe", "The Cook"))
        self.assertEqual(result.ingredients, ["1 lb sprouts"])
        self.assertNotIn("dessert", result.tags)

    def test_facebook_share_link_to_blocked_reel_uses_watch_page(self):
        def fetch(url):
            if "share" in url:
                raise FetchError("HTTP 400", "https://www.facebook.com/reel/55/?s=x")
            self.assertEqual(url, "https://www.facebook.com/watch/?v=55")
            return url, facebook_page("Soup\nIngredients:\n1 cup stock & salt")

        with patch.object(social, "fetch_page", side_effect=fetch):
            result = social.extract_social_recipe("https://www.facebook.com/share/r/abc/")
        self.assertEqual(result.ingredients, ["1 cup stock & salt"])
        self.assertEqual((result.recipe_status, result.channel), ("partial_recipe", "Some Kitchen"))
        self.assertEqual(result.url, "https://www.facebook.com/watch/?v=55")

    def test_unreadable_posts_are_still_saved(self):
        for page in ({"side_effect": FetchError("HTTP 403", "https://fb.watch/x")},
                     {"return_value": ("https://fb.watch/x", "<title>Discover Popular Videos | Facebook</title>")}):
            with patch.object(social, "fetch_page", **page):
                result = social.extract_social_recipe("https://fb.watch/x")
            self.assertEqual(result.recipe_status, "video_only")
            self.assertIn("Paste recipe text", result.warnings[0])

    def test_follows_recipe_link_but_not_social_links(self):
        linked = RecipeSiteExtraction(url="x", recipe_title="Soup", ingredients=["a"], instructions=["b"])
        page = facebook_page("So good! instagram.com/me RECIPE: https://soup.example.com/best-soup/")
        with patch.object(social, "fetch_page", return_value=("https://www.facebook.com/x", page)), \
                patch.object(social, "extract_recipe_site", return_value=linked) as site:
            result = social.extract_social_recipe("https://www.facebook.com/x")
        site.assert_called_once_with("https://soup.example.com/best-soup/")
        self.assertEqual((result.recipe_title, result.recipe_status), ("Soup", "complete_recipe"))


class FetchTests(unittest.TestCase):
    def test_refuses_local_addresses(self):
        for url in ("http://localhost:8080/health", "http://127.0.0.1/", "http://192.168.1.1/", "file:///etc/passwd"):
            with self.subTest(url), self.assertRaises(FetchError):
                fetch_page(url)


class CogTests(unittest.IsolatedAsyncioTestCase):
    async def test_submission_saves_tiktok_recipe(self):
        cog = RecipeCommandsCog(MagicMock())
        cog.db = MagicMock()
        cog.db.add_recipe.return_value = {"success": True, "recipe_id": 1}
        cog.db.get_recipe.return_value = {"recipe_id": 1, "title": "Sprouts", "status": "complete_recipe"}
        interaction = MagicMock()
        interaction.followup.send = AsyncMock()
        page = tiktok_page(["Sprouts", "Ingredients:", "1 lb sprouts", "Steps:", "1. Roast them well"])
        with patch.object(social, "fetch_page", return_value=("u", page)):
            await cog.handle_recipe_submission(interaction, url="www.tiktok.com/t/abc/")
        saved = cog.db.add_recipe.call_args.args[0]
        self.assertEqual((saved["source_type"], saved["source_video_id"], saved["title"]), ("tiktok", "123", "Sprouts"))
        self.assertEqual(saved["instructions"], ["Roast them well"])


if __name__ == "__main__":
    unittest.main()
