##
## SORABOT, 2026
## main.py
## File description:
## Main entry point for SoraBot. Loads environment variables and starts the bot.
##

import os
from dotenv import load_dotenv

load_dotenv(dotenv_path=".env")

from models.sorabot_class import sora_bot

sora_bot.run(os.getenv("TOKEN"))
