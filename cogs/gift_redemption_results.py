"""Gift code Redemption History viewer: per-account outcomes (redeemed / already
redeemed / failed) for a chosen code, paginated and filterable by alliance."""

import asyncio
import sqlite3
import logging

import discord

from .pimp_my_bot import theme, safe_edit_message, check_interaction_user, menu_timeout
from .permission_handler import PermissionManager

logger = logging.getLogger('gift')

PAGE_SIZE = 20

# Reuse the proven RTL helpers shared with bear_track / attendance: an LRM prefix
# keeps the whole line left-to-right (so icons/numbers/parens stay in order) while
# each RTL name is wrapped in an FSI…PDI isolate.
from .bear_track import _isolate_rtl, _ltr_line


SUCCESS_STATUSES = {"SUCCESS", "SAME TYPE EXCHANGE"}
ALREADY_STATUSES = {"RECEIVED"}
# The code itself is bad/expired. It is still a recorded failed attempt for the
# account that reached the API, so it belongs in Failed (with its API reason).
CODE_LEVEL_STATUSES = {"CDK_NOT_FOUND", "USAGE_LIMIT", "TIME_ERROR"}

STATUS_LABELS = {
    "SUCCESS": "Redeemed (SUCCESS)",
    "SAME TYPE EXCHANGE": "Redeemed (SAME TYPE EXCHANGE)",
    "RECEIVED": "Already redeemed (RECEIVED)",
    "TOO_POOR_SPEND_MORE": "VIP/spend requirement not met (TOO_POOR_SPEND_MORE)",
    "TOO_SMALL_SPEND_MORE": "Furnace level too low (TOO_SMALL_SPEND_MORE)",
    "TIME_ERROR": "Code expired (TIME_ERROR)",
    "CDK_NOT_FOUND": "Code not found (CDK_NOT_FOUND)",
    "USAGE_LIMIT": "Usage limit reached (USAGE_LIMIT)",
    "ROLE_NOT_EXIST": "Account no longer exists (ROLE_NOT_EXIST)",
    "STATE_MISMATCH": "Wrong state on file (STATE_MISMATCH)",
    "NO_STATE": "No state on file (NO_STATE)",
    "CONNECTION_ERROR": "Connection error (CONNECTION_ERROR)",
    "TIMEOUT_RETRY": "API timeout/rate limit (TIMEOUT_RETRY)",
    "CAPTCHA_INVALID": "Captcha failed (CAPTCHA_INVALID)",
    "CAPTCHA_TOO_FREQUENT": "Captcha cooldown (CAPTCHA_TOO_FREQUENT)",
    "LOGIN_EXPIRED_MID_PROCESS": "Login expired (LOGIN_EXPIRED_MID_PROCESS)",
    "SIGN_ERROR": "Signature/configuration error (SIGN_ERROR)",
    "UNKNOWN_API_RESPONSE": "Unknown API response (UNKNOWN_API_RESPONSE)",
    "DB_UNAVAILABLE": "Bot database unavailable (DB_UNAVAILABLE)",
    "ERROR": "Error (ERROR)",
    "NOT_ATTEMPTED": "Not attempted yet",
}

BUCKET_ORDER = ("success", "already", "failed", "missing")
BUCKET_META = {
    "success": ("Redeemed", "verifiedIcon"),
    "already": ("Already", "giftIcon"),
    "failed": ("Failed", "deniedIcon"),
    "missing": ("Missing", "hourglassIcon"),
}


def _bucket(status: str) -> str:
    if status in SUCCESS_STATUSES:
        return "success"
    if status in ALREADY_STATUSES:
        return "already"
    if status == "NOT_ATTEMPTED":
        return "missing"
    return "failed"


def _load_results(giftcode: str, cursor_rows, allowed_ids=None, users_rows=None):
    """Merge redemption rows with the current registry.

    Registry members without a user_giftcodes row are included as
    NOT_ATTEMPTED. This keeps old invalid codes (for example VIP1219 and
    WINTER1219) visible in detail even when no attempt was ever recorded.
    Historical rows for FIDs no longer in the registry are preserved too.
    """
    attempted = {r[0]: (r[1], r[2] if len(r) > 2 else None) for r in cursor_rows}
    users = {}
    if users_rows is None:
        try:
            with sqlite3.connect('db/users.sqlite', timeout=30.0) as uconn:
                users_rows = uconn.execute(
                    "SELECT fid, nickname, alliance FROM users").fetchall()
        except sqlite3.Error:
            users_rows = []
    for fid, nickname, alliance in users_rows:
        alliance = str(alliance) if alliance is not None else None
        if allowed_ids is None or alliance in allowed_ids or fid in attempted:
            users[fid] = (nickname, alliance)

    rows = []
    for fid in sorted(set(users) | set(attempted), key=lambda value: str(value)):
        nickname, alliance = users.get(fid, (None, None))
        if allowed_ids is not None and alliance not in allowed_ids:
            continue
        status, ts = attempted.get(fid, ("NOT_ATTEMPTED", None))
        rows.append({
            "fid": fid,
            "nickname": nickname or str(fid),
            "alliance": alliance,
            "status": status,
            "bucket": _bucket(status),
            "ts": ts,
        })
    order = {bucket: index for index, bucket in enumerate(BUCKET_ORDER)}
    rows.sort(key=lambda r: (order[r["bucket"]], r["status"], r["nickname"].casefold(), str(r["fid"])))
    return rows


async def show_redeem_results(cog, interaction: discord.Interaction, selected_code=None):
    """Entry point from the main Gift Code menu."""
    is_admin, _ = PermissionManager.is_admin(interaction.user.id)
    if not is_admin:
        msg = f"{theme.deniedIcon} Only bot admins can view redeem history."
        if interaction.response.is_done():
            await interaction.followup.send(msg, ephemeral=True)
        else:
            await interaction.response.send_message(msg, ephemeral=True)
        return

    cog.cursor.execute("""
        SELECT giftcode, date, validation_status
        FROM gift_codes
        ORDER BY CASE validation_status WHEN 'validated' THEN 0 WHEN 'pending' THEN 1 ELSE 2 END,
                 date DESC
        LIMIT 25
    """)
    codes = cog.cursor.fetchall()
    alliances, is_global = PermissionManager.get_admin_alliances(
        interaction.user.id, interaction.guild_id or 0
    )
    allowed_ids = None if is_global else {str(aid) for aid, _ in alliances}

    view = RedeemHistoryView(cog, interaction.user.id, codes, alliances, allowed_ids)
    if selected_code and any(code == selected_code for code, *_ in codes):
        await view.load_code(selected_code)
    await safe_edit_message(interaction, embed=view.build_embed(), view=view, content=None)
    view.message = await interaction.original_response()


class RedeemHistoryView(discord.ui.View):
    """One-screen Redemption History: code dropdown + alliance filter + status
    toggles + pagination. Everything but the code dropdown and Back is disabled
    until a code is selected."""

    def __init__(self, cog, user_id, codes, alliances, allowed_ids):
        super().__init__(timeout=menu_timeout())
        self.cog = cog
        self.user_id = user_id
        self.codes = codes                  # [(giftcode, date), ...]
        self.alliances = alliances          # [(alliance_id, name), ...]
        self.allowed_ids = allowed_ids      # None => global (all)
        self.message = None

        self.selected_code = None
        self.all_rows = []                  # permission-scoped rows for selected code
        self.alliance_filter = None         # None => all accessible
        self.active_buckets = set(BUCKET_ORDER)
        self.page = 0
        self._build_components()

    async def interaction_check(self, interaction: discord.Interaction) -> bool:
        return await check_interaction_user(interaction, self.user_id)

    # --- data helpers ---------------------------------------------------
    def _alliance_rows(self):
        if self.alliance_filter is None:
            return self.all_rows
        return [r for r in self.all_rows if r["alliance"] == self.alliance_filter]

    def _counts(self, rows):
        counts = {bucket: 0 for bucket in BUCKET_ORDER}
        for r in rows:
            counts[r["bucket"]] = counts.get(r["bucket"], 0) + 1
        return counts

    def _code_meta(self):
        for row in self.codes:
            if row[0] == self.selected_code:
                return row[1], row[2] if len(row) > 2 else None
        return None, None

    def _visible_rows(self, rows):
        return [r for r in rows if r["bucket"] in self.active_buckets]

    def _alliance_name(self, alliance_id):
        for aid, name in self.alliances:
            if str(aid) == str(alliance_id):
                return name
        return f"Alliance {alliance_id}"

    # --- rendering ------------------------------------------------------
    def build_embed(self) -> discord.Embed:
        if not self.codes:
            return discord.Embed(
                title=f"{theme.archiveIcon} Redemption History",
                description="No gift codes have been added yet.",
                color=theme.emColor1,
            )
        if self.selected_code is None:
            return discord.Embed(
                title=f"{theme.archiveIcon} Redemption History",
                description=(
                    "Pick a gift code above to see which accounts redeemed it, "
                    "already had it, failed (and why), or have not attempted it yet."
                ),
                color=theme.emColor1,
            )

        arows = self._alliance_rows()
        counts = self._counts(arows)
        visible = self._visible_rows(arows)

        total_pages = max(1, (len(visible) + PAGE_SIZE - 1) // PAGE_SIZE)
        self.page = max(0, min(self.page, total_pages - 1))
        page_rows = visible[self.page * PAGE_SIZE:(self.page + 1) * PAGE_SIZE]

        date, validation_status = self._code_meta()
        header = (
            f"Status: **{validation_status or 'unknown'}**"
            + (f"  ·  Added: **{date}**" if date else "")
            + f"\n{theme.verifiedIcon} Redeemed: `{counts['success']}`  "
            f"{theme.giftIcon} Already: `{counts['already']}`  "
            f"{theme.deniedIcon} Failed: `{counts['failed']}`  "
            f"{theme.hourglassIcon} Not attempted: `{counts['missing']}`"
        )

        lines = []
        attempted = counts["success"] + counts["already"] + counts["failed"]
        if attempted == 0:
            lines.append(
                f"{theme.infoIcon} No redemption attempts are recorded for this code. "
                "Current registry members are shown as not attempted."
            )
            lines.append("")
        failed_reasons = {}
        for row in arows:
            if row["bucket"] == "failed":
                failed_reasons[row["status"]] = failed_reasons.get(row["status"], 0) + 1
        if failed_reasons:
            lines.append("**Failed by reason:**")
            for status, count in sorted(failed_reasons.items(), key=lambda item: (-item[1], item[0])):
                lines.append(f"• {STATUS_LABELS.get(status, status)}: `{count}`")
            lines.append("")

        if not page_rows:
            lines.append("_No accounts match the current filters._")
        else:
            icons = {b: getattr(theme, BUCKET_META[b][1]) for b in BUCKET_ORDER}
            for r in page_rows:
                label = STATUS_LABELS.get(r["status"], r["status"])
                name = _isolate_rtl(r["nickname"])
                lines.append(_ltr_line(f"{icons[r['bucket']]} **{name}** (`{r['fid']}`) - {label}"))

        scope = "All alliances" if self.alliance_filter is None else self._alliance_name(self.alliance_filter)
        return discord.Embed(
            title=f"{theme.archiveIcon} Redemption History - {self.selected_code}",
            description=(
                f"{header}\n"
                f"{theme.upperDivider}\n"
                + "\n".join(lines)
                + f"\n{theme.lowerDivider}\n"
                f"Scope: **{scope}**  ·  Page **{self.page + 1}/{total_pages}**"
            ),
            color=theme.emColor1,
        )

    def _build_components(self):
        self.clear_items()
        has_code = self.selected_code is not None

        # Row 0: gift code picker (always active).
        if self.codes:
            options = []
            for row in self.codes:
                code, date = row[0], row[1]
                status = row[2] if len(row) > 2 else None
                description = " · ".join(str(part) for part in (status, date) if part) or None
                options.append(discord.SelectOption(
                    label=code[:100],
                    description=description[:100] if description else None,
                    value=code,
                    default=code == self.selected_code,
                ))
            code_select = discord.ui.Select(
                placeholder="Pick a gift code", options=options, row=0,
            )
            code_select.callback = self._on_code
            self.add_item(code_select)

        # Row 1: alliance filter (only when more than one is accessible).
        if self.alliances and len(self.alliances) > 1:
            opts = [discord.SelectOption(
                label="All alliances", value="__all__",
                default=self.alliance_filter is None,
            )]
            for aid, name in self.alliances[:24]:
                opts.append(discord.SelectOption(
                    label=name[:100], value=str(aid),
                    default=str(aid) == str(self.alliance_filter),
                ))
            asel = discord.ui.Select(
                placeholder="Filter by alliance", options=opts, row=1, disabled=not has_code,
            )
            asel.callback = self._on_alliance
            self.add_item(asel)

        # Row 2: status filter toggles with live counts (disabled until a code).
        counts = self._counts(self._alliance_rows())
        for bucket in BUCKET_ORDER:
            title, icon_name = BUCKET_META[bucket]
            on = bucket in self.active_buckets
            btn = discord.ui.Button(
                label=f"{title} ({counts[bucket]})",
                emoji=getattr(theme, icon_name),
                style=discord.ButtonStyle.success if on else discord.ButtonStyle.secondary,
                row=2,
                disabled=not has_code,
            )
            btn.callback = self._make_toggle(bucket)
            self.add_item(btn)

        # Row 3: pagination (disabled until a code).
        prev_btn = discord.ui.Button(label="Prev", emoji=f"{theme.prevIcon}", style=discord.ButtonStyle.primary, row=3, disabled=not has_code)
        prev_btn.callback = self._prev
        self.add_item(prev_btn)
        next_btn = discord.ui.Button(label="Next", emoji=f"{theme.nextIcon}", style=discord.ButtonStyle.primary, row=3, disabled=not has_code)
        next_btn.callback = self._next
        self.add_item(next_btn)

        # Row 4: Back only (returns to the gift menu).
        back_btn = discord.ui.Button(label="Back", emoji=f"{theme.backIcon}", style=discord.ButtonStyle.secondary, row=4)
        back_btn.callback = self._back
        self.add_item(back_btn)

    async def _refresh(self, interaction: discord.Interaction):
        self._build_components()
        await safe_edit_message(interaction, embed=self.build_embed(), view=self, content=None)

    async def load_code(self, code):
        self.selected_code = code
        columns = {row[1] for row in self.cog.cursor.execute("PRAGMA table_info(user_giftcodes)")}
        ts_column = "last_attempt_at" if "last_attempt_at" in columns else "NULL"
        self.cog.cursor.execute(
            f"SELECT fid, status, {ts_column} FROM user_giftcodes WHERE giftcode = ?",
            (self.selected_code,),
        )
        cursor_rows = self.cog.cursor.fetchall()
        self.all_rows = await asyncio.to_thread(
            _load_results, self.selected_code, cursor_rows, self.allowed_ids)
        self.alliance_filter = None
        self.active_buckets = set(BUCKET_ORDER)
        self.page = 0
        self._build_components()

    # --- callbacks ------------------------------------------------------
    async def _on_code(self, interaction: discord.Interaction):
        await interaction.response.defer()
        await self.load_code(interaction.data["values"][0])
        await safe_edit_message(interaction, embed=self.build_embed(), view=self, content=None)

    async def _on_alliance(self, interaction: discord.Interaction):
        value = interaction.data["values"][0]
        self.alliance_filter = None if value == "__all__" else value
        self.page = 0
        await self._refresh(interaction)

    def _make_toggle(self, bucket):
        async def _toggle(interaction: discord.Interaction):
            if bucket in self.active_buckets:
                self.active_buckets.discard(bucket)
            else:
                self.active_buckets.add(bucket)
            self.page = 0
            await self._refresh(interaction)
        return _toggle

    async def _prev(self, interaction: discord.Interaction):
        self.page -= 1
        await self._refresh(interaction)

    async def _next(self, interaction: discord.Interaction):
        self.page += 1
        await self._refresh(interaction)

    async def _back(self, interaction: discord.Interaction):
        await self.cog.show_gift_menu(interaction)
