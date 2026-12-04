"""Commandes Discord : envoi des YAML et APWORLD, vérification et génération."""
import io
import logging
import time

import discord
from discord import app_commands
from discord.ext import commands

import uploads
from checks import archipelago_admin, is_admin
from jobs import JobError, JobRunner, Result
from uploads import Library, UploadError

log = logging.getLogger("uploads")
NO_MENTIONS = discord.AllowedMentions.none()
STATUS = {"ok": "✅", "failed": "❌", "unchecked": "❔"}
# état du YAML (résultat du test de génération), dit en toutes lettres pour ne pas le confondre avec l'APWORLD
STATUS_LABELS = {"ok": "génération réussie", "failed": "génération en échec", "unchecked": "pas encore testé"}


def safe(text: str) -> str:
    return discord.utils.escape_markdown(str(text))


def code_block(text: str, limit: int = 1500) -> str:
    text = text.replace("```", "'''")
    return f"```\n{text[:limit]}{'…' if len(text) > limit else ''}\n```"


def log_file(result: Result) -> list[discord.File]:
    if not result.log:
        return []
    return [discord.File(io.BytesIO(result.log.encode()), filename="generation.log")]


def describe_yaml(meta: dict) -> str:
    return f"**{safe(', '.join(meta['names']))[:80]}** — {safe(', '.join(meta['games']))[:80]}"


def format_participants(worlds: list[tuple[int, list[str], list[str], str]],
                        custom: set[str] = frozenset()) -> list[str]:
    """worlds : (joueur, noms, jeux possibles, état) de chaque monde ; custom : jeux des APWORLD envoyés."""
    def plural(n: int, word: str, plural_word: str) -> str:
        return f"{n} {word if n < 2 else plural_word}"

    players: dict[int, list[str]] = {}
    for uid, names, games, status in worlds:
        game = safe(" ou ".join(games) or "?")[:150]
        state = f"-# YAML : {STATUS.get(status, '❔')} {STATUS_LABELS.get(status, STATUS_LABELS['unchecked'])}"
        # reconnu par le manifeste ; sinon : jeu officiel, APWORLD pas envoyé ou sans manifeste
        sent = [safe(g)[:50] for g in games if g in custom]
        if sent:
            state += " ┃ APWORLD : 📦 envoyé" + (f" pour {', '.join(sent)}" if len(games) > 1 else "")
        players.setdefault(uid, []).append(f"▫️ **{game}** — {safe(' / '.join(names))[:80]}\n{state}")
    # les jeux tirés au sort ne sont pas connus avant la génération
    distinct = {games[0] for _, _, games, _ in worlds if len(games) == 1}
    found = [status for *_, status in worlds]
    counts = [f"{icon} {found.count(status)} {STATUS_LABELS[status]}"
              for status, icon in STATUS.items() if status in found]
    lines = [f"**{plural(len(players), 'joueur', 'joueurs')} · {plural(len(worlds), 'jeu', 'jeux')}** "
             f"({plural(len(distinct), 'titre différent', 'titres différents')})", "YAML : " + " · ".join(counts)]
    for uid, rows in players.items():
        lines += ["", f"<@{uid}> ({plural(len(rows), 'jeu', 'jeux')})", *rows]
    return lines


def pages(lines: list[str], limit: int = 1900) -> list[str]:
    out = [""]
    for line in lines:
        if len(out[-1]) + len(line) + 1 > limit:
            out.append("")
        out[-1] += line[:limit] + "\n"
    return out


class Uploads(commands.Cog):
    yaml_group = app_commands.Group(name="yaml", description="Ton fichier de joueur Archipelago", guild_only=True)
    apworld_group = app_commands.Group(name="apworld", description="Mondes personnalisés (APWORLD)", guild_only=True)

    def __init__(self, bot: commands.Bot, library: Library, runner: JobRunner):
        self.bot = bot
        self.library = library
        self.runner = runner

    # --- vérification -------------------------------------------------

    async def check_yaml(self, gid: int, key: str) -> tuple[str, list[discord.File]]:
        """Génère un monde avec ce seul YAML ; renvoie (compte rendu, fichiers à joindre)."""
        meta = self.library.yamls(gid).get(key)
        if not meta:
            return "YAML introuvable.", []
        sha, label = meta["sha"], describe_yaml(meta)
        try:
            result = await self.runner.run([self.library.yaml_path(gid, key)], self.library.apworld_paths(gid),
                                           full=False)
        except (JobError, OSError) as e:
            return f"❔ {label} : enregistré mais non vérifié. {e}", []
        self.library.set_yaml_status(gid, key, sha, "ok" if result.ok else "failed")
        if result.ok:
            return f"✅ {label} : la génération réussit.", []
        text = f"❌ {label} : la génération échoue.\n{code_block(result.error)}"
        if result.failed_worlds:
            text += f"APWORLD non chargés : {', '.join(result.failed_worlds)[:200]}"
        if "No world found to handle game" in result.error:
            text += "\nJeu personnalisé ? Envoie son APWORLD avec `/apworld send`."
        return text, log_file(result)

    async def reply(self, interaction: discord.Interaction, text: str, files: list[discord.File] = ()):
        """Réponse privée différée. Le jeton d'une interaction expire après 15 min : au-delà, message privé."""
        text = text[:2000]
        try:
            await interaction.followup.send(text, files=list(files), ephemeral=True, allowed_mentions=NO_MENTIONS)
        except discord.HTTPException:
            for f in files:
                f.reset()
            try:
                await interaction.user.send(text, files=list(files), allowed_mentions=NO_MENTIONS)
            except discord.HTTPException:
                log.exception("Impossible de transmettre le résultat")

    async def announce(self, gid: int, text: str, ping: int | None = None, fallback=None) -> bool:
        """Message dans le salon configuré avec /apserver, sinon dans `fallback` (le salon de la commande) :
        les envois ont souvent lieu avant que la partie soit hébergée. Seul `ping` peut être notifié."""
        channel_id = self.library.store.guild(gid)["channel"]
        configured = self.bot.get_channel(channel_id) if channel_id else None
        mentions = discord.AllowedMentions(users=[discord.Object(ping)], roles=False, everyone=False) if ping \
            else NO_MENTIONS
        for channel in (configured, fallback):
            if channel is None:
                continue
            try:
                await channel.send(text[:2000], allowed_mentions=mentions)
                return True
            except discord.DiscordException:
                log.exception("Impossible d'écrire dans le salon %s", channel.id)
        return False

    async def download(self, attachment: discord.Attachment, limit: int) -> bytes:
        if attachment.size > limit:
            raise UploadError(f"Fichier trop gros ({limit // 1024} Ko maximum).")
        try:
            return await attachment.read()
        except discord.HTTPException:
            raise UploadError("Impossible de télécharger le fichier depuis Discord, réessaie.")

    # --- /yaml --------------------------------------------------------

    async def yaml_autocomplete(self, interaction: discord.Interaction, current: str):
        """Les YAML du joueur ; un admin voit aussi ceux des autres."""
        admin = is_admin(interaction.user)
        choices = []
        for key, meta in self.library.yamls(interaction.guild_id).items():
            label = f"{', '.join(meta['names'])} — {key.split('_', 1)[1]}"[:100]
            if (admin or meta["owner"] == interaction.user.id) and current.lower() in label.lower():
                choices.append(app_commands.Choice(name=label, value=key[:100]))
        return choices[:25]

    def owned_yaml(self, interaction: discord.Interaction, key: str) -> dict | None:
        meta = self.library.yamls(interaction.guild_id).get(key)
        if meta and (meta["owner"] == interaction.user.id or is_admin(interaction.user)):
            return meta
        return None

    @yaml_group.command(name="send", description="Envoie ton YAML : le bot l'enregistre et teste la génération")
    @app_commands.describe(file="Ton fichier .yaml (un envoi avec le même nom remplace le précédent)")
    async def yaml_send(self, interaction: discord.Interaction, file: discord.Attachment):
        gid = interaction.guild_id
        await interaction.response.defer(ephemeral=True, thinking=True)
        try:
            data = await self.download(file, uploads.MAX_YAML_SIZE)
            key = self.library.add_yaml(gid, interaction.user.id, file.filename, data)
        except UploadError as e:
            return await self.reply(interaction, f"❌ {e}")
        text, files = await self.check_yaml(gid, key)
        await self.reply(interaction, text, files)

    @yaml_group.command(name="check", description="Relance le test de génération d'un YAML")
    @app_commands.describe(file="Le YAML à vérifier")
    @app_commands.autocomplete(file=yaml_autocomplete)
    async def yaml_check(self, interaction: discord.Interaction, file: str):
        if not self.owned_yaml(interaction, file):
            return await interaction.response.send_message("YAML introuvable parmi les tiens.", ephemeral=True)
        await interaction.response.defer(ephemeral=True, thinking=True)
        await self.reply(interaction, *await self.check_yaml(interaction.guild_id, file))

    @yaml_group.command(name="remove", description="Retire un YAML de la partie")
    @app_commands.describe(file="Le YAML à retirer")
    @app_commands.autocomplete(file=yaml_autocomplete)
    async def yaml_remove(self, interaction: discord.Interaction, file: str):
        meta = self.owned_yaml(interaction, file)
        if not meta:
            return await interaction.response.send_message("YAML introuvable parmi les tiens.", ephemeral=True)
        self.library.remove_yaml(interaction.guild_id, file)
        await interaction.response.send_message(f"🗑️ {describe_yaml(meta)} retiré.", ephemeral=True,
                                                allowed_mentions=NO_MENTIONS)

    @yaml_group.command(name="list", description="Liste les YAML envoyés et le résultat de leur vérification")
    async def yaml_list(self, interaction: discord.Interaction):
        yamls = self.library.yamls(interaction.guild_id)
        lines = [f"{STATUS.get(m['status'], '❔')} {describe_yaml(m)} (<@{m['owner']}>)" for m in yamls.values()]
        await interaction.response.defer(ephemeral=True)
        for page in pages(lines or ["Aucun YAML envoyé (`/yaml send`)."]):
            await self.reply(interaction, page)

    # --- /apworld -----------------------------------------------------

    async def apworld_autocomplete(self, interaction: discord.Interaction, current: str):
        """Les APWORLD du joueur ; un admin voit aussi ceux des autres."""
        admin = is_admin(interaction.user)
        return [app_commands.Choice(name=name, value=name)
                for name, m in sorted(self.library.apworlds(interaction.guild_id).items())
                if (admin or m["owner"] == interaction.user.id) and current.lower() in name.lower()][:25]

    @apworld_group.command(name="send", description="Envoie un APWORLD (monde personnalisé)")
    @app_commands.describe(file="Le fichier .apworld")
    async def apworld_send(self, interaction: discord.Interaction, file: discord.Attachment):
        gid, uid = interaction.guild_id, interaction.user.id
        await interaction.response.defer(ephemeral=True, thinking=True)
        try:
            data = await self.download(file, uploads.MAX_APWORLD_SIZE)
            name, meta = self.library.add_apworld(gid, uid, file.filename, data, is_admin(interaction.user))
        except UploadError as e:
            return await self.reply(interaction, f"❌ {e}")
        game = f" ({safe(meta['game'])})" if meta["game"] else ""
        # les YAML de ce jeu, plus tous ceux qui n'étaient pas encore bons
        keys = [k for k, m in self.library.yamls(gid).items()
                if m["status"] != "ok" or not meta["game"] or meta["game"] in m["games"]]
        intro = f"Je vérifie {len(keys)} YAML…" if keys else \
            "Aucun YAML à vérifier pour l'instant : le test aura lieu au prochain `/yaml send`."
        await self.reply(interaction, f"📦 `{name}.apworld`{game} enregistré. {intro}")
        await self.announce(gid, f"📦 <@{uid}> a envoyé `{name}.apworld`{game}.", fallback=interaction.channel)
        await self.recheck(interaction, keys)

    async def recheck(self, interaction: discord.Interaction, keys: list[str]):
        """Revérifie des YAML : publie chaque résultat et envoie un récapitulatif à l'auteur de la commande."""
        gid = interaction.guild_id
        summary, unposted = [], 0
        for key in keys:
            yaml_meta = self.library.yamls(gid).get(key)
            if not yaml_meta:  # retiré pendant les vérifications précédentes
                continue
            owner = yaml_meta["owner"]
            text, _ = await self.check_yaml(gid, key)
            if not await self.announce(gid, f"<@{owner}> {text}", ping=owner, fallback=interaction.channel):
                unposted += 1
            status = self.library.yamls(gid).get(key, {}).get("status")
            summary.append(f"{STATUS.get(status, '❔')} {describe_yaml(yaml_meta)} (<@{owner}>)")
        if not summary:
            return
        title = "Vérification terminée :"
        if unposted:
            title += (f"\n⚠️ {unposted} résultat(s) non publiés : le bot n'a pas le droit d'écrire dans ce salon "
                      "(détail d'une erreur : `/yaml check`).")
        for page in pages([title, *summary]):
            await self.reply(interaction, page)

    @apworld_group.command(name="list", description="Liste les APWORLD envoyés")
    async def apworld_list(self, interaction: discord.Interaction):
        found = self.library.apworlds(interaction.guild_id)
        lines = [f"`{n}` — {safe(m['game'] or 'jeu non précisé')} · {m['size'] // 1024} Ko (<@{m['owner']}>)"
                 for n, m in sorted(found.items())]
        await interaction.response.defer(ephemeral=True)
        for page in pages(lines or ["Aucun APWORLD envoyé (`/apworld send`)."]):
            await self.reply(interaction, page)

    @apworld_group.command(name="remove", description="Supprime un APWORLD (son auteur ou un admin)")
    @app_commands.describe(name="APWORLD à supprimer")
    @app_commands.autocomplete(name=apworld_autocomplete)
    async def apworld_remove(self, interaction: discord.Interaction, name: str):
        meta = self.library.apworlds(interaction.guild_id).get(name)
        if not meta or (meta["owner"] != interaction.user.id and not is_admin(interaction.user)):
            return await interaction.response.send_message("APWORLD introuvable parmi les tiens.", ephemeral=True)
        self.library.remove_apworld(interaction.guild_id, name)
        await interaction.response.send_message(f"🗑️ `{name}.apworld` supprimé.", ephemeral=True)

    # --- /participants ------------------------------------------------

    @app_commands.command(name="participants", description="Affiche les participants, leurs jeux et les totaux")
    @app_commands.guild_only()
    async def participants(self, interaction: discord.Interaction):
        worlds = self.library.worlds(interaction.guild_id)
        if not worlds:
            return await interaction.response.send_message("Aucun participant : aucun YAML envoyé (`/yaml send`).",
                                                           ephemeral=True)
        await interaction.response.defer()
        custom = {m["game"] for m in self.library.apworlds(interaction.guild_id).values()}
        for page in pages(format_participants(worlds, custom)):
            await interaction.followup.send(page, allowed_mentions=NO_MENTIONS)

    # --- /generate ----------------------------------------------------

    @app_commands.command(name="generate", description="Génère le multiworld avec tous les YAML envoyés (admin)")
    @app_commands.guild_only()
    @archipelago_admin()
    async def generate(self, interaction: discord.Interaction):
        gid = interaction.guild_id
        yamls = self.library.yamls(gid)
        if not yamls:
            return await interaction.response.send_message("Aucun YAML envoyé (`/yaml send`).", ephemeral=True)
        await interaction.response.defer(ephemeral=True, thinking=True)
        paths = [self.library.yaml_path(gid, key) for key in yamls]
        count = len(paths)
        try:
            result = await self.runner.run(paths, self.library.apworld_paths(gid), full=True)
        except (JobError, OSError) as e:
            return await self.reply(interaction, f"❌ {e}")
        if not result.ok:
            return await self.reply(interaction, f"❌ La génération du multiworld ({count} YAML) échoue.\n"
                                                 f"{code_block(result.error)}", log_file(result))
        filename = f"AP_{time.strftime('%Y%m%d_%H%M%S')}.zip"
        path = self.library.root / str(gid) / "last_generation.zip"
        try:
            path.write_bytes(result.output)
        except OSError as e:
            log.exception("Impossible d'enregistrer le zip")
            path = f"non enregistré ({e.strerror})"
        text = (f"✅ Multiworld généré avec {count} YAML. ⚠️ Le zip contient le spoiler.\n"
                "Pour héberger la partie : envoie-le sur https://archipelago.gg/uploads")
        if len(result.output) > interaction.guild.filesize_limit:
            return await self.reply(interaction, f"{text}\nTrop gros pour Discord. Sur le serveur du bot : `{path}`")
        await self.reply(interaction, text, [discord.File(io.BytesIO(result.output), filename=filename)])
        await self.announce(gid, f"🎲 Le multiworld a été généré avec succès ({count} YAML).",
                            fallback=interaction.channel)
