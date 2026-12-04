import json
import logging
import os
import random
import signal
import shutil
import asyncio
import time
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path

import discord
import pandas as pd
from discord.ext import commands, tasks

from pretix_donations import PretixDonations
from configuration import Config, load_toml
from snippets import Snippet, load_snippets

logging.basicConfig(level=logging.INFO)
logger = logging.getLogger("bot")

CONFIG_PATH = Path("config.toml")
config = load_toml(CONFIG_PATH)

# Each game lives in img/<key>/logos (revealed) and img/<key>/logos_anonymous (question).
IMG_DIR = Path("img")

QUESTION_SECONDS = 8
CODE_SECONDS = 20  # reading code takes longer than recognizing a logo


@dataclass
class GameSet:
    """A guessing game: a CSV plus the logos in img/<key>/logos and img/<key>/logos_anonymous."""

    key: str
    csv: str
    button: str  # label of the button that starts it
    title: str  # title for the ranking
    question: str  # question shown above the logo
    style: discord.ButtonStyle
    noun: str = "Logos"
    seconds: int = QUESTION_SECONDS
    db: pd.DataFrame = field(default_factory=pd.DataFrame)

    @property
    def names(self) -> set[str]:
        return set(self.db["Name"])

    @property
    def total(self) -> int:
        return len(self.db)

    def reveal(self, answer: str) -> tuple[str, discord.File | None]:
        """Text and image shown after a correct answer."""
        row = self.db[self.db["Name"] == answer].iloc[0]
        text = f"**{row['Name']}**, {row['Country']}"
        if isinstance(row["Website"], str):
            text += f"\n{row['Website']}"
        return text, discord.File(self.logos_dir / row["File"], filename="revealed.png")

    @property
    def logos_dir(self) -> Path:
        return IMG_DIR / self.key / "logos"

    @property
    def anon_dir(self) -> Path:
        return IMG_DIR / self.key / "logos_anonymous"

    def load(self):
        """Load the CSV, keeping only the entries that have both images."""
        db = pd.read_csv(self.csv)
        has_images = db["File"].map(
            lambda f: (self.logos_dir / f).is_file() and (self.anon_dir / f).is_file()
        )
        if (~has_images).any():
            logger.warning(
                "[%s] ignoring %d entries without images", self.key, int((~has_images).sum())
            )
        self.db = db[has_images].reset_index(drop=True)
        logger.info("[%s] %d logos available", self.key, len(self.db))


@dataclass
class CodeGame:
    """Guess the output of a Python snippet (see snippets.py)."""

    key: str = "code"
    button: str = "Python Code"
    title: str = "Top 10 Python Code"
    style: discord.ButtonStyle = discord.ButtonStyle.danger
    noun: str = "Snippets"
    seconds: int = CODE_SECONDS
    snippets: list[Snippet] = field(default_factory=list)

    @property
    def names(self) -> set[str]:
        return {s.name for s in self.snippets}

    @property
    def total(self) -> int:
        return len(self.snippets)

    def load(self):
        self.snippets = load_snippets()
        logger.info("[%s] %d snippets available", self.key, len(self.snippets))

    def reveal(self, answer: str) -> tuple[str, discord.File | None]:
        snippet = next(s for s in self.snippets if s.name == answer)
        text = f"Output:\n```\n{snippet.options[snippet.correct]}\n```"
        if snippet.source.startswith("http"):
            text += f"\nSource: {snippet.source}"
        return text, None


SETS: dict[str, GameSet | CodeGame] = {
    "pyladies": GameSet(
        key="pyladies",
        csv="clean_db.csv",
        button="PyLadies Guesser",
        title="Top 10 PyLadies Guesser",
        question="Which PyLadies chapter is this one?",
        style=discord.ButtonStyle.primary,
    ),
    "python": GameSet(
        key="python",
        csv="clean_db_python.csv",
        button="Python Guesser",
        title="Top 10 Python Guesser",
        question="Which Python community is this one?",
        style=discord.ButtonStyle.success,
    ),
    "code": CodeGame(),
}

GRACE_SECONDS = 1.5  # tolerance for network latency
MAX_BACKUPS = 20

GREEN = 0x2ECC71
RED = 0xDA373C
ORANGE = 0xFF8331


def new_stats() -> dict:
    return {"correct": 0, "incorrect": 0, "seen": [], "streak": 0}


def score(stats: dict) -> int:
    """+1 per correct answer, -1 per two incorrect answers."""
    return stats["correct"] - stats["incorrect"] // 2


def ranking(user_state: dict, set_key: str) -> list[tuple[str, dict]]:
    """Players of one game sorted by points; ties are broken by fewer incorrect answers."""
    players = [(k, v[set_key]) for k, v in user_state.items() if set_key in v]
    return sorted(players, key=lambda kv: (-score(kv[1]), kv[1]["incorrect"]))


def _get_intents() -> discord.Intents:
    """Default intents are enough: admin commands are triggered by mentioning the bot."""
    return discord.Intents.default()


class Bot(commands.Bot):
    def __init__(self, sets: dict[str, GameSet | CodeGame]):
        super().__init__(command_prefix=commands.when_mentioned, intents=_get_intents())
        # user_id -> {set_key: {"correct", "incorrect", "seen", "streak"}}
        self.user_state: dict = {}
        # In-memory only: user_id -> {"set", "qid", "answer", "expires"}
        self.pending: dict[str, dict] = {}
        self.user_file_path = Path("users.json")
        self.sets = sets

    async def setup_hook(self):
        # Runs once, unlike on_ready which also fires on every reconnect
        self.user_state = self._load_state()
        # Older files stored the PyLadies stats directly on the user
        for user in self.user_state.values():
            if "correct" in user:
                user.update({"pyladies": {k: user.pop(k) for k in ("correct", "incorrect", "seen", "streak") if k in user}})
                user["pyladies"].setdefault("streak", 0)
        logger.info("Users: %d", len(self.user_state))
        self.backup.start()

    def _load_state(self) -> dict:
        """Read the scores; if the file is damaged, use the newest valid backup.

        If nothing can be read the bot refuses to start, instead of starting
        empty and overwriting the scores later.
        """
        path = self.user_file_path
        if not path.exists():
            return {}
        backups = sorted(Path("bak").glob(f"{path}.bak.*"), reverse=True)
        for candidate in [path, *backups]:
            try:
                with candidate.open("r") as f:
                    state = json.load(f)
                if candidate != path:
                    logger.error("%s is damaged, restored the scores from %s", path, candidate)
                return state
            except (json.JSONDecodeError, OSError):
                logger.exception("Could not read %s", candidate)
        raise SystemExit(f"{path} and its backups are unreadable, refusing to start empty")

    def get_stats(self, user_id: str, set_key: str) -> dict:
        user = self.user_state.setdefault(user_id, {})
        stats = user.setdefault(set_key, new_stats())
        # Fields added to new_stats() in the future appear for existing players too
        for key, default in new_stats().items():
            stats.setdefault(key, default)
        return stats

    def save_state(self):
        """Atomically write the scores to disk.

        This runs in the event loop without awaiting, so answers from
        players playing at the same time are never interleaved.
        """
        tmp = self.user_file_path.with_suffix(".tmp")
        with tmp.open("w") as f:
            json.dump(self.user_state, f)
            f.flush()
            os.fsync(f.fileno())
        tmp.replace(self.user_file_path)

    @tasks.loop(minutes=10)
    async def backup(self):
        self.save_state()
        bak_dir = Path("bak")
        bak_dir.mkdir(exist_ok=True)
        dt = int(datetime.now().timestamp())
        shutil.copyfile(self.user_file_path, bak_dir / f"{self.user_file_path}.bak.{dt}")
        # Keep only the latest backups
        for old in sorted(bak_dir.glob(f"{self.user_file_path}.bak.*"))[:-MAX_BACKUPS]:
            old.unlink()

    async def close(self):
        self.backup.cancel()
        await super().close()
        self.save_state()


# Messages shown after answering. "code" is used by the Python Code game, "logo" by the others.
MESSAGES = {
    "logo": {
        "correct": [
            "That's correct!",
            "Good guess ;)",
            "Perfect!",
            "You are...correct!",
            "Correct answer",
            "It seems you knew the logo!",
            "Too easy? You are correct :D",
        ],
        "incorrect": [
            "No, that's incorrect",
            "Mmm, maybe next time",
            "Sadly, that's incorrect",
            "Almost, but no",
            "Better to try again",
            "Wrong answer",
            "The logo was maybe difficult to guess :(",
        ],
        "late": [
            "Time's up!",
            "Too slow, the clock won this round",
        ],
    },
    "code": {
        "correct": [
            "That's correct!",
            "You run Python in your head!",
            "The interpreter agrees with you",
            "Nice, you read that code like a pro",
            "Correct! No debugger needed",
            "Too easy? Time for a one-liner",
            "That's the output!",
        ],
        "incorrect": [
            "No, that's not what it prints",
            "SyntaxError: wrong answer",
            "The interpreter disagrees",
            "Did you read the code, or just the options?",
            "It works on my machine... but not like that",
            "That one was a tricky snippet :(",
            "Almost, but Python thinks otherwise",
        ],
        "late": [
            "Time's up! The code is still running...",
            "TimeoutError: too slow",
        ],
    },
}


class OptionButton(discord.ui.Button):
    def __init__(self, bot: Bot, label: str, qid: int, row: int = 0):
        super().__init__(style=discord.ButtonStyle.secondary, label=label[:80], row=row)
        self.bot = bot
        self.qid = qid

    async def callback(self, interaction: discord.Interaction):
        user_id = str(interaction.user.id)
        pending = self.bot.pending.get(user_id)

        if pending is None or pending["qid"] != self.qid:
            embed = discord.Embed(
                title="\N{HEAVY EXCLAMATION MARK SYMBOL} Oops...",
                colour=RED,
                description="This question is no longer active.\nPress a **Guesser** button to get a new one!",
            )
            await interaction.response.send_message(embed=embed, ephemeral=True, delete_after=4)
            return

        del self.bot.pending[user_id]
        game = self.bot.sets[pending["set"]]
        messages = MESSAGES["code" if isinstance(game, CodeGame) else "logo"]
        stats = self.bot.get_stats(user_id, game.key)
        late = time.time() > pending["expires"]
        correct = not late and self.label == pending["label"]
        file = None

        if correct:
            stats["correct"] += 1
            stats["streak"] += 1
            stats["seen"].append(pending["answer"])
            extra, file = game.reveal(pending["answer"])
            desc = f"## {random.choice(messages["correct"])}\n{extra}"
            if stats["streak"] >= 2:
                desc += f"\n\n\N{FIRE} Streak: **{stats['streak']}**"
            embed = discord.Embed(
                title="\N{WHITE HEAVY CHECK MARK} Correct!", colour=GREEN, description=desc
            )
            if file:
                embed.set_image(url="attachment://revealed.png")
        else:
            stats["incorrect"] += 1
            stats["streak"] = 0
            text = random.choice(messages["late" if late else "incorrect"])
            embed = discord.Embed(
                title="\N{CROSS MARK} " + ("Too late" if late else "Incorrect"),
                colour=RED,
                description=f"## {text}\nYou can try again!",
            )

        self.bot.save_state()
        kwargs = {"file": file} if file else {}
        await interaction.response.send_message(
            embed=embed, ephemeral=True, delete_after=4, **kwargs
        )


class ScoreButton(discord.ui.Button):
    def __init__(self, bot: Bot, channel_id: int, label: str, style=discord.ButtonStyle.secondary):
        super().__init__(style=style, label=label)
        self.bot = bot
        self.channel_id = channel_id

    async def callback(self, interaction: discord.Interaction):
        user_id = str(interaction.user.id)
        user = self.bot.user_state.get(user_id)
        if not user:
            title = "No score found"
            desc = (
                "There is **no registry** of your score.\n"
                f"Start playing in <#{self.channel_id}>"
            )
        else:
            title = "Your score"
            parts = []
            for game in self.bot.sets.values():
                if game.key not in user:
                    continue
                stats = user[game.key]
                ranked = ranking(self.bot.user_state, game.key)
                pos = next(i for i, (k, _) in enumerate(ranked) if k == user_id)
                points = score(stats)
                text = (
                    f"## {game.button}\n"
                    f"**{points} points** \N{BULLET} #{pos + 1} of {len(ranked)}\n"
                    f"**{stats['correct']}** correct and **{stats['incorrect']}** incorrect answers.\n"
                    f"{game.noun} you got right: **{len(game.names.intersection(stats['seen']))}/{game.total}**"
                )
                if stats["streak"] >= 2:
                    text += f"\nCurrent streak: **{stats['streak']}** \N{FIRE}"
                if pos > 0:
                    ahead = score(ranked[pos - 1][1]) - points
                    text += f"\nYou are {ahead} point(s) behind the next place."
                if stats["seen"]:
                    text += f"\nLatest ones you got right: {', '.join(stats['seen'][-5:])}"
                parts.append(text)
            desc = "\n\n".join(parts) or "There is **no registry** of your score."

        embed = discord.Embed(title=title, colour=RED, description=desc[:4000])
        await interaction.response.send_message(embed=embed, ephemeral=True, delete_after=10)


class SimpleButton(discord.ui.Button):
    def __init__(self, bot: Bot, game: GameSet):
        super().__init__(style=game.style, label=game.button)
        self.bot = bot
        self.game = game

    def _distractors(self, answer: pd.Series) -> list[str]:
        """One entry from the same region (harder), one from anywhere else."""
        db = self.game.db
        others = db[db["Name"] != answer["Name"]]
        same_region = others[others["Region"] == answer["Region"]]
        first = (same_region if len(same_region) else others).sample(n=1)["Name"].iloc[0]
        rest = others[others["Name"] != first]
        second = rest.sample(n=1)["Name"].iloc[0]
        return [first, second]

    async def callback(self, interaction: discord.Interaction):
        user_id = str(interaction.user.id)
        game = self.game
        if len(game.db) < 3:
            embed = discord.Embed(
                title="Coming soon", colour=ORANGE, description="This guesser is not ready yet."
            )
            await interaction.response.send_message(embed=embed, ephemeral=True, delete_after=6)
            return

        stats = self.bot.get_stats(user_id, game.key)
        remaining = game.db[~game.db["Name"].isin(stats["seen"])]
        if remaining.empty:
            embed = discord.Embed(
                title="\N{PARTY POPPER} You know them all!",
                colour=GREEN,
                description=f"You have guessed **every** logo of the {game.button}. Amazing!",
            )
            await interaction.response.send_message(embed=embed, ephemeral=True, delete_after=8)
            return

        answer = remaining.sample(n=1).iloc[0]
        options = self._distractors(answer) + [answer["Name"]]
        random.shuffle(options)
        logger.info("User %s [%s] question: %s, options: %s", user_id, game.key, answer["Name"], options)

        qid = random.getrandbits(32)
        expires = time.time() + game.seconds
        self.bot.pending[user_id] = {
            "set": game.key,
            "qid": qid,
            "answer": answer["Name"],
            "label": answer["Name"][:80],  # OptionButton truncates labels to 80 chars
            "expires": expires + GRACE_SECONDS,
        }

        embed = discord.Embed(
            title=game.question,
            colour=RED,
            description=f"Time runs out <t:{int(expires)}:R>!",
        )
        embed.set_image(url="attachment://secret.png")
        img = discord.File(game.anon_dir / answer["File"], filename="secret.png")

        view = discord.ui.View(timeout=None)
        for o in options:
            view.add_item(OptionButton(self.bot, label=o, qid=qid))

        await interaction.response.send_message(
            embed=embed, view=view, file=img, ephemeral=True, delete_after=game.seconds
        )


class CodeButton(discord.ui.Button):
    def __init__(self, bot: Bot, game: CodeGame):
        super().__init__(style=game.style, label=game.button, emoji="\N{SKULL}")
        self.bot = bot
        self.game = game

    async def callback(self, interaction: discord.Interaction):
        user_id = str(interaction.user.id)
        game = self.game
        if not game.snippets:
            embed = discord.Embed(
                title="Coming soon", colour=ORANGE, description="This guesser is not ready yet."
            )
            await interaction.response.send_message(embed=embed, ephemeral=True, delete_after=6)
            return

        stats = self.bot.get_stats(user_id, game.key)
        remaining = [s for s in game.snippets if s.name not in stats["seen"]]
        if not remaining:
            embed = discord.Embed(
                title="\N{PARTY POPPER} You know them all!",
                colour=GREEN,
                description=f"You have solved **every** snippet of {game.button}. Amazing!",
            )
            await interaction.response.send_message(embed=embed, ephemeral=True, delete_after=8)
            return

        snippet = random.choice(remaining)
        # Shuffle the options so the correct one is not always in the same place
        values = list(snippet.options.values())
        random.shuffle(values)
        letters = ["A", "B", "C"]
        correct_letter = letters[values.index(snippet.options[snippet.correct])]
        logger.info("User %s [%s] snippet: %s", user_id, game.key, snippet.name)

        qid = random.getrandbits(32)
        expires = time.time() + game.seconds
        self.bot.pending[user_id] = {
            "set": game.key,
            "qid": qid,
            "answer": snippet.name,
            "label": correct_letter,
            "expires": expires + GRACE_SECONDS,
        }

        options = "\n".join(f"**{l}**\n```\n{v}\n```" for l, v in zip(letters, values))
        embed = discord.Embed(
            title="What does this code print?",
            colour=RED,
            description=(
                f"Time runs out <t:{int(expires)}:R>!\n"
                f"```py\n{snippet.code}\n```\n{options}"
            ),
        )

        view = discord.ui.View(timeout=None)
        for l in letters:
            view.add_item(OptionButton(self.bot, label=l, qid=qid))

        await interaction.response.send_message(
            embed=embed, view=view, ephemeral=True, delete_after=game.seconds
        )


class Game(commands.Cog):
    def __init__(self, bot: Bot, channel_id: int, ranking_channel_id: int):
        self.bot = bot
        self.channel_id = channel_id
        self.ranking_channel_id = ranking_channel_id
        self.started = False
        self.ranking_message: discord.Message | None = None

    def _ranking_embeds(self) -> list[discord.Embed]:
        embeds = []
        for game in self.bot.sets.values():
            embed = discord.Embed(title=game.title, colour=ORANGE)
            top = [(k, v) for k, v in ranking(self.bot.user_state, game.key) if score(v) > 0][:10]
            if not top:
                embed.description = "No scores yet. Be the first one!"
            for i, (k, v) in enumerate(top):
                embed.add_field(
                    name="", value=f"{i + 1}. <@{k}> ({score(v)} points)", inline=False
                )
            embeds.append(embed)
        return embeds

    @tasks.loop(minutes=1)
    async def update_ranking(self):
        channel = self.bot.get_channel(self.ranking_channel_id)
        embeds = self._ranking_embeds()
        try:
            if self.ranking_message is not None:
                await self.ranking_message.edit(embeds=embeds)
                return
        except discord.NotFound:
            pass
        await channel.purge()
        self.ranking_message = await channel.send(embeds=embeds)

    @commands.Cog.listener()
    async def on_ready(self):
        # on_ready fires again after reconnects; only set up once
        if self.started:
            return
        self.started = True

        channel = self.bot.get_channel(self.channel_id)
        await channel.purge()
        self.update_ranking.start()

        emoji_diamond = "\N{SMALL ORANGE DIAMOND}"
        emoji_party = "\N{FACE WITH PARTY HORN AND PARTY HAT}"
        emoji_trophy = "\N{TROPHY}"

        view = discord.ui.View(timeout=None)
        for game in self.bot.sets.values():
            button = CodeButton if isinstance(game, CodeGame) else SimpleButton
            view.add_item(button(self.bot, game))
        view.add_item(ScoreButton(self.bot, self.channel_id, "Check your score"))

        embed = discord.Embed(
            title="How many PyLadies and Python community logos do you know? (2026 edition)",
            colour=ORANGE,
        )
        embed.add_field(
            name=f"{emoji_diamond} Three games, pick yours!",
            value=(
                f"**PyLadies Guesser**: which chapter is this logo? ({QUESTION_SECONDS} seconds)\n"
                f"**Python Guesser**: which community is this logo? ({QUESTION_SECONDS} seconds)\n"
                f"**Python Code**: what does this snippet print? ({CODE_SECONDS} seconds)"
            ),
            inline=False,
        )
        embed.add_field(
            name="\N{WARNING SIGN} Warning about the red button",
            value=(
                "**Python Code** is *extremely* difficult. Side effects may include "
                "staring at `~-n`, doubting everything you know about `==`, and "
                "sudden urges to rewrite your code in one line. "
                "Proceed at your own risk. \N{SKULL}"
            ),
            inline=False,
        )
        embed.add_field(name="\u200b", value="\N{BOX DRAWINGS LIGHT HORIZONTAL}" * 20, inline=False)
        embed.add_field(
            name=f"{emoji_diamond} Rules",
            value=(
                "**+1 point** for each correct answer, **-1 point** for every two incorrect ones. "
                "Play as many times as you want! Each game has its own score and ranking."
            ),
            inline=False,
        )
        embed.add_field(
            name=f"{emoji_trophy} Prizes!",
            value="The **top player of each game** will win a PyCharm License!",
            inline=False,
        )
        embed.add_field(
            name=f"Ready to play? {emoji_party}",
            value=f"Rankings are updated every minute on <#{self.ranking_channel_id}>",
            inline=False,
        )

        await channel.send(embed=embed, view=view)

    @commands.command(name="reset_score")
    @commands.has_permissions(administrator=True)
    async def reset_score(self, ctx: commands.Context, member: discord.Member | None = None):
        """Reset one player's scores (mention the bot, then a user) or everyone's (no user)."""
        if member is None:
            self.bot.user_state.clear()
            self.bot.pending.clear()
            msg = "All scores were reset."
        else:
            self.bot.user_state.pop(str(member.id), None)
            self.bot.pending.pop(str(member.id), None)
            msg = f"Score of {member.display_name} was reset."
        self.bot.save_state()
        await ctx.reply(msg, delete_after=10)

    async def cog_unload(self) -> None:
        channel = self.bot.get_channel(self.channel_id)
        await channel.purge()

        await channel.send(
            embed=discord.Embed(
                title="PyLadiesCon Game \N{PARTY POPPER}\N{SNAKE}",
                description="The game bot is currently offline. Stay tuned!",
                color=0xE5287A,
            )
        )


async def main():
    # Stop gracefully (saving the scores) when the process is asked to terminate
    loop = asyncio.get_running_loop()
    for sig in (signal.SIGTERM, signal.SIGINT):
        loop.add_signal_handler(sig, lambda: asyncio.ensure_future(bot.close()))

    async with bot:
        await bot.add_cog(
            Game(bot, config["game"]["CHANNEL_ID"], config["game"]["RANKING_CHANNEL_ID"])
        )
        if Config().PRETIX_ENABLED:
            await bot.add_cog(PretixDonations(bot))
        else:
            logging.getLogger(__name__).warning(
                "Pretix configuration is incomplete; PretixDonations is disabled"
            )
        token = os.environ.get("DISCORD_BOT_TOKEN") or config["general"]["TOKEN"]
        await bot.start(token)


if __name__ == "__main__":
    for game in SETS.values():
        game.load()
    bot = Bot(SETS)

    try:
        asyncio.run(main())
    except KeyboardInterrupt:
        logger.info("Received KeyboardInterrupt, exiting...")
