"""
Bridge to the review_analyzer scraper.
Handles spawning and managing the scraper subprocess.
"""
import asyncio
import logging
import os
import sys
from pathlib import Path

import discord

from config import REVIEW_ANALYZER_PATH, SCRAPER_TIMEOUT_SECONDS

logger = logging.getLogger(__name__)


class ScraperBridge:
    """Interface to the review_analyzer scraper via subprocess."""

    @staticmethod
    def get_scraper_path() -> Path:
        """Get the path to the review_analyzer project."""
        config_path = Path(REVIEW_ANALYZER_PATH).expanduser()
        bot_root = Path(__file__).parent.parent
        analyzer_path = config_path if config_path.is_absolute() else (bot_root / config_path).resolve()
        if analyzer_path.exists():
            return analyzer_path

        raise FileNotFoundError(
            f"review_analyzer project not found at {analyzer_path}"
        )

    @staticmethod
    def get_python(analyzer_path: Path) -> str:
        """Use review_analyzer's own environment if it has one, else the bot's Python."""
        venv_python = analyzer_path / ".venv" / "bin" / "python"
        return str(venv_python) if venv_python.exists() else sys.executable

    @staticmethod
    async def scrape_show(imdb_id: str, content_type: str = "tvSeries") -> dict:
        """
        Trigger a scrape for a show/movie using the review_analyzer scraper.

        Args:
            imdb_id: IMDb ID (e.g., "tt4574334")
            content_type: "tvSeries" or "movie"

        Returns:
            Dict with status, output, and any errors
        """
        try:
            analyzer_path = ScraperBridge.get_scraper_path()
            scraper_script = analyzer_path / "imdb_scraper_project" / "run_scraper.py"

            if not scraper_script.exists():
                return {
                    "success": False,
                    "error": f"Scraper script not found at {scraper_script}",
                    "imdb_id": imdb_id
                }

            # Build command
            cmd = [
                ScraperBridge.get_python(analyzer_path),
                str(scraper_script),
                imdb_id,
                "--yes"  # Auto-confirm prompts
            ]

            logger.info(f"Spawning scraper: {' '.join(cmd)}")

            # Spawn subprocess
            process = await asyncio.create_subprocess_exec(
                *cmd,
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.PIPE,
                cwd=str(analyzer_path),
                env={**os.environ, "PYTHONPATH": str(analyzer_path)}
            )

            logger.info(f"Scraper process spawned with PID {process.pid}")

            return {
                "success": True,
                "process": process,
                "imdb_id": imdb_id,
                "pid": process.pid
            }

        except Exception as e:
            logger.error(f"Error spawning scraper: {e}")
            return {
                "success": False,
                "error": str(e),
                "imdb_id": imdb_id
            }

    @staticmethod
    async def edit_status(interaction: discord.Interaction, message, embed: discord.Embed):
        """
        Edit a scrape status message.

        Interaction tokens expire after 15 minutes, which a scrape can outlast,
        so fall back to editing the message as the bot itself.
        """
        try:
            await message.edit(embed=embed)
        except discord.HTTPException:
            await interaction.channel.get_partial_message(message.id).edit(embed=embed)

    @staticmethod
    async def wait_for_scrape(process, timeout: int = SCRAPER_TIMEOUT_SECONDS) -> dict:
        """
        Wait for a scraper process to complete.

        Args:
            process: The asyncio Process object
            timeout: Max seconds to wait

        Returns:
            Dict with completion status, stdout, stderr
        """
        try:
            stdout, stderr = await asyncio.wait_for(
                process.communicate(),
                timeout=timeout
            )

            return {
                "success": process.returncode == 0,
                "returncode": process.returncode,
                "stdout": stdout.decode('utf-8', errors='replace'),
                "stderr": stderr.decode('utf-8', errors='replace')
            }

        except asyncio.TimeoutError:
            logger.warning(f"Scraper timed out after {timeout}s")
            process.kill()
            await process.wait()

            return {
                "success": False,
                "error": f"Scraper timed out after {timeout} seconds",
                "returncode": -1
            }

        except Exception as e:
            logger.error(f"Error waiting for scraper: {e}")
            return {
                "success": False,
                "error": str(e),
                "returncode": -1
            }
