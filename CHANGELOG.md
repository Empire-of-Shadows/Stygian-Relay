# Changelog

## [Unreleased] - 2026-12-31 (bigger files)

### Fixed
- **Bigger files are copied.** The bot now follows Discord's current upload limit of the server the
  copy goes to: 20 MB per file, 50 MB at boost level 2 and 100 MB at level 3. Before, files over
  25 MB were always left out, and servers below level 2 stopped at 10 MB.
- **Several files in one message no longer count as one.** Each file is checked on its own, with up
  to 100 MB in total per message. Files left out are still listed under the copy with the reason.

## [Unreleased] - 2026-12-31 (shorter credit line)

### Changed
- **The credit line on forwarded copies no longer links to our gaming server.** It is now only
  "Powered by Empire of Shadows". How often it appears is unchanged, and premium servers still never
  get it.

## [Unreleased] - 2026-12-31 (Manager Role description)

### Changed
- **The Manager Role setting says up front that bot roles can't be used.** Discord still lists them
  in the admin panel's role picker, and picking one was already refused.

## [Unreleased] - 2026-12-30 (holiday artwork on the dashboard)

### Added
- **Holiday Artwork is on the dashboard too.** You can switch the holiday pictures on or off in
  the server settings, not only in the admin panel.

### Changed
- **The change history names a rule deleted in Discord.** It used to say only that a rule was
  deleted. Rules deleted before this update still show without a name.

## [Unreleased] - 2026-12-30 (delete a server's data, create from the dashboard)

### Added
- **Delete Server Data in the admin panel.** Members with Manage Server can delete what the bot
  stores for their server, rules and settings included, and start over without removing the bot.
  The bot lists what goes and what stays first, and asks you to type the server's ID.
- **Create a channel or role from the dashboard.** The channel pickers in the rule editor and the
  log channel setting have a **Create** button for a new channel, and the Manager Role setting has
  one for a new role. It is picked for you right away; save as usual.

### Changed
- **Resuming a rule says when one of its channels was deleted.** The rule is still switched on, but
  the dashboard now tells you which channel is gone, so you know why nothing is copied.

### Fixed
- **The rule editor works on a phone.** Its form was squeezed into a strip too narrow to use.
- **The dashboard has its own icon on a phone's home screen,** with the holiday versions too.

## [Unreleased] - 2026-12-29 (messages with links)

### Fixed
- **Messages with links are no longer lost when the bot may not read a channel's history.** They
  are now copied, though the link preview can be missing. The admin panel and the dashboard still
  say which permission to give so previews come back.

## [Unreleased] - 2026-12-29 (missing permissions are shown and explained)

### Added
- **You can see why a rule stopped.** When the bot is not allowed to read a rule's source or post
  in its destination, the admin panel and the dashboard now say which rule, which channel and which
  permission. In Discord the rule is marked in **Forwarding Rules** and explained on **Feature
  Toggles**; on the dashboard it shows on the Overview page, on the rule's card and in the rule
  editor. It disappears by itself once the rule works again.
- **A Grant permissions button** appears when the permission is missing in the whole server. When
  only one channel blocks the bot, the text says so instead, because the button would not help.
- **Resuming a rule tells you what it still lacks.** The rule is always switched on; if it cannot
  forward yet, or its copies will be incomplete, the dashboard says so at once.
- **A log channel the bot can no longer post in is shown too.**

### Changed
- **A refused channel now names everything that is missing at once,** on both ends of a rule, in
  the same words in Discord and on the dashboard.
- **The dashboard also refuses a destination where the bot lacks only View Channel.** The Discord
  panel already did.
- **A long inbound allowlist is shortened on the Feature Toggles page** ("... and 12 more"). The
  text box still shows the whole list.

### Privacy
- For each rule a missing permission stops, the bot notes the server, the rule, the channel, the
  missing permission and when. The note names no member and is deleted once the rule works, or
  when the bot leaves the server.

## [Unreleased] - 2026-12-29 (privacy and holiday wording)

### Fixed
- **The privacy texts now name the technical logs.** `/privacy` said your IP address is not
  stored. When you use the dashboard, its log files do hold your IP address, along with your
  name and ID. `/privacy`, the Privacy page and the Privacy Policy now say so. What is logged
  has not changed.

### Changed
- **Holiday Artwork says what it covers:** the pictures in the bot's messages, not the bot's
  avatar and banner.

## [Unreleased] - 2026-12-26 (one word for a setting that is not set)

### Changed
- **A setting that has no value yet now always reads "Not set",** in the admin panel and in the
  dashboard's pickers. A role nobody picked, such as the Manager Role, used to read "Not
  assigned" in the panel and "-- not set --" on the dashboard. Only the words changed, no
  setting did.

## [Unreleased] - 2026-12-25 (dashboard, privacy, premium and help corrections)

### Fixed
- **"Where your messages go" respects choices made for one server.** If you paused relaying
  or hid your name in a single server with `/privacy`, the page now says so there instead of
  showing its routes as copying you.
- **You can export or delete your data for a server you have left.** The page offered those
  servers, then refused them.
- **The stats page covers exactly the days it says,** today included. It used to touch one
  more day than its average was divided by.
- **Change history names more things:** who added a rule in Discord, who gave or removed
  premium, and which rule was edited.
- **Removing premium posts one notice in the log channel instead of two.**
- **A long automatic rule name is shortened,** so a rule added in Discord can always be
  edited on the dashboard.
- **`/help` opens even if one of its pictures is missing.**
- **Wording that did not match what the bot does** was corrected in the help, the setup
  guide, the privacy pages, the rule editor and the premium page. The daily limit switch is
  now called Daily Limit Notice everywhere.

## [Unreleased] - 2026-12-25 (forwarding fixes)

### Fixed
- **"Images and videos" and "File attachments" are now separate choices.** Ticking only one
  of them used to copy both. A rule with only "Images and videos" ticked no longer copies a
  message for its documents, and the other way round.
- **Text still arrives when the bot may not attach files.** Without the Attach Files
  permission in the destination, a message with a file was not copied at all. Its text is
  now copied with a line saying what is missing.
- **Stickers are no longer lost.** A long message copied in parts keeps its sticker, and a
  sticker from another server is linked instead of stopping the full copy.
- **More links are recognised,** such as open.spotify.com and old.reddit.com, so a rule for
  embeds or media waits for their preview.
- **Discord's own messages are not copied,** such as "pinned a message" and server boosts.
- **A rule is switched off when the only role it copies is deleted,** and one that uses a
  deleted channel or role is also caught if the bot was offline at the time. The log channel
  is told each time, and deleting a channel used by several rules handles every one of them.

## [Unreleased] - 2026-12-25 (a rule for a few members never copies everyone)

### Fixed
- **A rule that only copies certain members no longer starts copying everyone.** This could
  happen when the last member on its list deleted their data, or when nothing on the list
  was a real member ID. Such a rule now copies nobody until an admin changes the list, and
  the rule editor explains why.
- **The rule editor only accepts real member IDs.** Anything that is not a number is pointed
  out and has to be fixed before the rule can be saved.

## [Unreleased] - 2026-12-25 (forwarded messages with files that went missing)

### Fixed
- **A message with files is no longer lost when Discord refuses the copy.** In some cases
  nothing arrived at all. The destination now gets a shorter copy with a link to the
  original message.
- **A problem with one forwarding rule no longer stops the others.** When several rules
  copy the same message and one of them fails, the rest still get their copies.

## [Unreleased] - 2026-12-25 (editing a forwarding rule on the dashboard)

### Fixed
- **Changes to an existing forwarding rule can be saved on the dashboard again.** The page
  could misread the last digits of the rule's channels, so saving any change was refused
  with "That channel is not in this server", even when you had not touched the channels.
- **The Forwarding rules page shows the right channels.** Because of the same mistake, a
  rule could show a number instead of its channel's name, or be marked as copying into
  another server when it did not.

## [Unreleased] - 2026-12-24 (a removed bot shows on the dashboard within seconds)

### Fixed
- **A server the bot was removed from stops showing as added on the dashboard within
  seconds.** Before, after the bot was removed from a server, the dashboard could keep
  showing that server as added, with its rules and settings, for up to five minutes. It
  now shows it as not added within about 15 seconds, so you can invite the bot again
  straight away.

## [Unreleased] - 2026-12-23 (a note missing since 2026-12-07)

### Added
- **Feature use is counted per server, never per person.** Since 2026-12-07 the bot counts
  how many times each of its commands and buttons is used in each server, per day, so we can
  see which parts of it get used and look after them. It does not record who used anything,
  and the counts are deleted after about 13 months. A small number of Empire of Shadows staff
  can see these counts along with each server's name and member count. The privacy policy
  explains this. This went live on 2026-12-07 and should have been noted here then.

## [Unreleased] - 2026-12-23 (settings field names for screen readers)

### Fixed
- **Screen readers now read each field's name on the dashboard's settings pages and in the
  rule editor.** Before, a screen reader announced a dropdown, text box or list of
  checkboxes without saying which setting it was. Each field is now tied to its name, and
  any explanation or error shown under it is read out too. Nothing looks different.

## [Unreleased] - 2026-12-23 (dashboard when Discord cannot be reached)

### Fixed
- **The dashboard no longer fails with a server error when Discord cannot be reached.**
  If Discord did not answer at all (a dropped connection or a timeout), a page or a save
  that needed to ask it something could fail outright. It now behaves as it already did
  when Discord answered with nothing useful: the page still loads, a list that could not
  be read comes up empty, and a save that could not be checked says so and can be tried
  again.
- **The same now holds when Discord answers with something unreadable.** On the rare
  occasion Discord's answer arrives garbled, the dashboard treats it the same way
  instead of failing with a server error.

## [Unreleased] - 2026-12-23 (dashboard pages open at the top)

### Fixed

- **A dashboard page now opens at the top.** Moving to another page used to keep the spot you had scrolled to on the last one, so the new page could open part way down. Going back or forward in your browser still returns you to where you were.

## [Unreleased] - 2026-12-20 (admin access checks)

### Fixed
- **Losing admin access now takes effect at once in an open admin panel.** Before, the panel
  checked who you were only when it opened, so someone whose admin role was taken away could
  keep changing settings from a panel that was still open. Now every button and every form
  checks again: if you no longer have access, nothing is changed, you are told why, and your
  open panels close.
- **The dashboard no longer lets in someone who is not in the server.** In a server where
  everyone holds Manage Server, a person who had left (or never joined) could still open that
  server's settings on the dashboard. They are now refused.
- **The dashboard checks your access again every time you save.** Saving settings, or adding,
  editing, pausing or deleting a forwarding rule, now asks Discord whether you are still an
  admin right then, instead of trusting an answer from up to a minute earlier. Changing the
  Manager Role also asks again whether you still hold Manage Server.
- **The Add Rule steps in the admin panel follow the same check.** Every pick and button in
  the step-by-step rule wizard now checks your access, like the rest of the panel.
- **`/help` shows the admin page only to current admins.** It used to decide once, when you
  opened it, so someone who lost admin access kept the admin page until they closed it. It
  now asks again on every page you pick, counts the Manager Role the same way the admin panel
  does, and shows only the member pages when it cannot tell.
- **A new role on the dashboard must be checked before it is saved.** Picking a new Manager
  Role, or adding a role to a rule's author filters, is now refused with "Could not check that
  role against this server's role list. Try again in a moment." when Discord does not answer,
  instead of being saved unchecked. Roles you already had and did not change are never
  checked again.
- **A server you just added the bot to shows up sooner.** The dashboard's server list could
  say the bot was missing for up to five minutes after you invited it. It now looks again
  when you manage a server the bot seems to be missing from, and the server pages reload the
  list when you come back to the tab.

### Changed
- **The README now lists Manage Roles,** which only the premium supporter role would need.
  That role is not switched on today.

## [Unreleased] - 2026-12-17 (the /privacy panel)

### Fixed
- **Deleting your data with `/privacy` no longer says "Deletion Failed" after it worked.** If
  the panel could not show the result (for example because it had already closed), your data
  was still removed, but the panel told you the deletion failed and to try again.
- **The `/privacy` panel answers more reliably when the bot is busy.** Opening it, switching
  tabs and flipping a privacy switch are answered straight away, so they no longer fail with
  "This interaction failed" when loading or saving your choices takes a moment.
- **A member deleting their data no longer undoes an admin's rule edit.** Deleting your data
  takes your ID out of each forwarding rule's allowed and blocked member lists. It used to
  rewrite the rule's whole author filter, so a change an admin saved to that rule's filters at
  the same moment could be lost, and a rule added or removed at that moment could leave your ID
  in place. Now only your ID is taken out, and nothing else in the rule is touched.
- **`/help` now says your privacy choices can cover one server.** It used to say you could
  only stop your messages being relayed anywhere; you can choose all your servers or just one,
  with `/privacy` or on the dashboard's Privacy page.

## [Unreleased] - 2026-12-17 (redrawn avatar, banner and tab icon)

### Changed
- **The slowly turning dashed ring around Stygian Relay's avatar now loops smoothly** instead of
  skipping once a cycle, in the everyday picture and in all three holiday versions.
- **Stygian Relay's still pictures now match its animation.** The avatar, the banner, the dashboard's
  browser tab icon and the picture in the dashboard header are taken from the middle of the
  animation, and the animated avatar starts on that same picture.

## [Unreleased] - 2026-12-17 (missing permissions in the log channel)

### Changed
- **The Core page now tells you when the bot has lost a permission in your Log Channel.** If
  the bot can no longer see, post or embed there, the page in `/admin panel` says which
  permission is missing. Before, the reports about paused rules and premium changes just
  stopped arriving with no word to anyone.

## [Unreleased] - 2026-12-17 (holiday artwork on the dashboard)

### Added
- **The web dashboard dresses up for the holidays too.** Its browser tab icon and the bot's
  picture in the page header now follow the same dates as the bot: Halloween for all of October, Christmas from
  December 1 to 25, and New Year from December 26 to January 3.

## [Unreleased] - 2026-12-17 (holiday artwork)

### Added
- **Stygian Relay's pictures now change for the holidays.** Halloween pictures show all of
  October, Christmas pictures from December 1 to 25, and New Year pictures from December 26
  to January 3. After that the standard pictures come back on their own. This covers `/help`,
  `/privacy`, `/premium status`, the rule notices in the admin panel, and the notices the bot
  posts in your log channel.
- **A switch to keep the standard pictures.** Admins can open `/admin panel`, choose
  **Holiday Artwork** and pick **Off** to keep the standard pictures all year in their server.
  It is on by default.
- **The bot's own profile picture and banner follow the same dates.** These are the same in
  every server, so the Holiday Artwork switch does not change them.

## [Unreleased] - 2026-12-16 (artwork without the ring)

### Changed
- **Stygian Relay's pictures no longer sit inside a dark card and ring.** Every picture the bot sends
  now stands on its own with a clear background, and the picture itself is larger and easier
  to read, on both dark and light Discord themes. The circular ring stays on the bot's profile
  picture only. A few animations move a little less far than before so the picture stays big
  for the whole loop. Nothing else about the messages changed.

## [Unreleased] - 2026-12-09 (relay artwork)

### Fixed
- **The relay artwork now actually shows up.** A new rule, a rule the bot switched off, the
  rule limit, the Add Rule wizard's channel warnings, the "Premium has ended" notice,
  `/premium status` and the `/privacy` panel now carry their own picture. Where the bot may
  not attach files, the message still arrives exactly as before, just without the picture.

## [Unreleased] - 2026-12-09 (feature counts on the staff page)

### Changed
- **The staff page's premium figures now count only what actually happened.** A premium
  command that was refused or changed nothing is no longer counted, and giving premium and
  taking it away are shown on separate lines.

## [Unreleased] - 2026-12-09 (servers removed while the bot was offline)

### Fixed
- **A server that removes the bot while the bot is offline now has its data deleted too.**
  Before, the bot only noticed a removal that happened while it was running, so a server that
  removed it during a restart kept its settings and rules forever. The bot now notices after it
  starts up (and checks again every hour), and deletes that server's data 48 hours after it
  noticed. Adding the bot back within that time keeps everything. A removal the bot sees as it
  happens still deletes the data straight away, as before.
- **Data left behind by servers that removed the bot earlier is now cleaned up.** Daily feature
  counts and stored server names left over from earlier removals are found by the same check
  and deleted 48 hours later.
- **Removing the bot now also deletes the server's daily forwarding count and cooldown
  timers.** Both used to expire on their own within a few days; they now go with the rest. If a
  removal's delete is interrupted, the bot finishes it on its next hourly check.

## [Unreleased] - 2026-12-08 (new /help and in-bot artwork)

### Changed
- **Refreshed the `/help` menu artwork.** Every `/help` page now displays custom Empire of
  Shadows relay signal crest art, including animated thumbnails on Overview and Forwarding,
  alongside matching artwork for active/paused rules, limits, premium, and privacy.
- **Removing the bot now also deletes the server's usage counts and name.** Its daily feature
  counts and its stored name, icon and member count are deleted straight away, together with
  its settings and forwarding rules.

### Fixed
- **The Privacy & Data page now shows the choices you made for one server.** Anything you set
  for a single server with `/privacy` is listed under that server, where you can turn it off or
  on again, and it is included in your data download. Saving the page no longer undoes a
  `/privacy` change you made while the page was open.
- **Switching servers on the dashboard now loads the new server's page fresh.** A page could
  keep showing the previous server's settings while the new one loaded, or after it failed to
  load, and saving could copy those old values onto the server you had just picked.
- **The dashboard now asks before a server switch throws away unsaved changes.** If you have
  edits you have not saved yet and pick another server from the server menu, it asks first:
  Discard and switch, or Stay to keep working on them.
- **Flipping one privacy switch no longer undoes another.** If you changed a privacy setting
  on the dashboard while `/privacy` was open, flipping a different switch in `/privacy` could
  quietly put the dashboard change back. Each switch now saves on its own.
- **The privacy switches no longer promise more than they do.** Their descriptions said they
  applied in every server even when you had picked This Server, and the overview called them
  account-wide. They now say they apply to the servers you picked.

## [Unreleased] - 2026-12-07 (steady dashboard layout)

### Changed
- **Headers, hero banners, and the server picker stay in place across pages.** Moving between
  the main overview, server pages, settings, forwarding rules, analytics, plan, change history,
  privacy, and staff pages no longer shifts or resizes the top navigation, hero banner, or
  server selector.

## [Unreleased] - 2026-12-06 (privacy controls in Discord)

### Added
- **The server selector stays on screen across pages.** The server picker now remains visible
  on every per-server overview and settings page and keeps you on the same section when you
  switch servers, replacing the old `← Servers` back button.
- **Manage your privacy and data from `/privacy`.** Run `/privacy` in any server to see what
  Stygian Relay stores, opt out of message relaying or author names directly in Discord, or
  remove your ID from forwarding rule filters for this server or all servers (confirmed by
  typing `DELETE`).

## [Unreleased] - 2026-12-05 (dashboard changes apply right away)

### Changed
- **Dashboard changes apply right away.** Rules, server settings and members' privacy
  choices saved on the dashboard now reach the bot the moment they are saved, instead of up to
  a minute later. A member who switches off "relay my messages" is no longer copied even once
  after saving. This works once the bot's database runs as a replica set; until then changes
  still apply within about a minute, as before.

### Fixed
- **The Status link in the dashboard's apps menu works.** It used to be called Health and
  pointed at an address that does not exist; it is now Status and opens
  eosofficial.club/status.
- **Names with symbols show correctly in admin messages.** A server owner, role, channel or
  category name with characters like `*` or `_` no longer turns the rest of an admin panel
  message or setup notice bold or italic.
- **A premium grant you took back stays taken back.** Premium carried over from the old
  redemption codes came back after the bot restarted if the owner had revoked it. It now
  stays revoked. The bot also remembers when premium was removed, so a repeated removal
  message from Discord no longer moves that date or starts the three days of grace over.
- **The plan shown always matches the plan you get.** If the bot's saved premium status fell
  behind a premium that is still active, the dashboard, `/premium status` and the admin
  panel could say "Free" while every premium feature kept working. They now say Premium,
  with the plan's name when it is known.
- **Only premium you actually had can end.** A one-time purchase that gets used up never
  counts as premium that ended, however soon after arriving it was used, and neither does a
  grant removed before it ever started. Such a server keeps working as a server that never
  had premium, with no "Premium has ended" message and no limit on the rules it already has
  switched on. A test premium from Discord that is removed again now gets its three days of
  grace and its message like any other.
- **A renewed subscription that ends again gets its own grace and message.** If premium
  came back by renewing the same subscription and later ended again, the bot treated it as
  the old ending: no new three days of grace and no "Premium has ended" message. Every new
  ending now gets both. A repeated message from Discord about premium that already ended
  still changes nothing.
- **The change history says when no "Premium has ended" message went out.** If the three
  days of grace ended before the message could be posted, the entry now says so.

## [Unreleased] - 2026-12-04 (daily limit, premium ending, forwarding switch)

### Added
- **When premium ends, nothing is switched off and you get three days of grace.** Your rules
  and settings stay exactly as you left them. Everything premium gives (more rules, the higher
  daily limit, copies without the "Powered by" line) keeps working for three days from the
  moment premium actually ended. After that only the free plan's share runs: the oldest rules
  up to the free limit keep forwarding, and newer ones stay switched on but do not forward.
  The Forwarding rules list, on the dashboard and in `/admin panel`, marks those rules and
  says when they stop or that premium has expired. The note goes away when you switch enough
  rules off, or the moment premium returns, and then everything works again at once with
  nothing to turn back on. The server's log channel is told once when premium ends, with the
  date things stop. The dashboard's change history always records it, even when no message
  could be posted, and says so. If Discord has a passing problem the bot tries again a few
  times; if there is no log channel, or the bot is not allowed to post in it, it does not keep
  trying. Removing and re-adding the bot, or a repeated message from Discord about the same
  ended premium, does not start the three days over or repeat the message, and a premium that
  ended long ago gets no late message, only the notes on the rules list.
- **A paying server is never limited by a stale record.** If the bot's saved premium status
  falls behind a premium that is still active, the server keeps every premium feature.
- **During those three days the pages say both numbers.** The dashboard's Plan page and home
  page, `/premium status` and the panel show how many rules keep forwarding and until when,
  and how many you can switch on (the free limit), instead of showing only the free number.
- **Rules beyond even premium's limit are marked too.** If more rules are switched on than
  premium allows, the ones past that limit are marked as not forwarding, on the dashboard and
  in the panel alike.
- **You can always edit, pause and delete your rules.** Editing a rule that is already on
  works whatever your plan, even with more rules on than the free limit. Only switching a
  rule on past the limit needs premium, and that is checked as the change is saved.
- **Servers that never had premium are not affected.** Rules they already have switched on
  keep forwarding as before; they simply cannot switch on more than the free limit.

### Fixed
- **The daily forwarding limit is never passed.** When several messages arrived at once close
  to the limit, or one message matched several rules, the bot could forward well past the
  day's limit. Each copy now takes its place in the day's allowance before it is sent, so the
  count stops exactly at the limit. When a message matches more rules than the day has left,
  it goes to the oldest rules first.
- **A server that turned Message Forwarding off no longer receives copies from other
  servers.** Rules from another server that point into it are skipped while its switch is
  off. This does not count as a problem with those rules, so they are not paused for it.
- **The daily limit notice is posted once, not once per message.** When several messages hit
  the limit at the same moment, each could post its own "Daily message forwarding limit
  reached" notice. Now only one is posted, and the next comes no sooner than 10 minutes later,
  as before. The same fix applies to the "Powered by Empire of Shadows" line on copies from
  free servers: a burst of copies no longer all carries it.

## [Unreleased] - 2026-12-04 (admin panel choices on the same page)

### Changed
- **Setting choices open on the same page in `/admin panel`.** Inside the Core section, when an
  admin picks the Manager Role or the Log Channel, its role or channel choices now appear right
  under the settings list on that page, instead of on a separate screen with a Back button.
  Picking the other setting swaps in its choices, and the list shows the new value as soon as it
  is saved. In Feature Toggles, the Inbound Forward Allowlist still opens a box to type in.
- **Feature Toggles are switched on and off right on their page.** Message Forwarding and
  Daily Limit Notice no longer open a page of their own that held nothing but an on/off button.
  Pick one in Feature Toggles and an Enabled or Disabled choice appears right there, and the list
  on that page shows whether each one is on. Your current settings are kept as they are.
- **Shorter notes on those choices.** The note under the Manager Role and Log Channel choices is
  now one short line that says only what the name does not, such as who can change the Manager
  Role and what the bot posts in the Log Channel.

### Fixed
- **The admin panel responds to a click straight away.** Moving between pages, going back, or
  switching a feature on or off in `/admin panel` is now answered the moment you click, and the
  page updates right after. Opening a section from the top of the panel no longer waits for the
  bot to tidy up the panel's other messages first. This removes the main cause of the occasional "This interaction
  failed" message when the bot was slow to finish.
- **Role filters work on messages with links.** A rule that blocks or allows members by role
  ignored their roles whenever the message held a link with a preview, such as a YouTube link.
  A blocked member's link could be copied, and an allowed member's link could be dropped. Copies
  of those messages also show the member's server nickname again.
- **Long messages keep their attachments.** When a message too long for one post was copied in
  parts, its pictures and files could arrive broken. They now arrive whole.

## [Unreleased] - 2026-12-04 (wiki links)

### Added
- **`/help` has a Wiki button.** It opens Stygian Relay's pages on the wiki, next to the
  Dashboard and Support Server buttons.
- **The dashboard now links to Stygian Relay's guide on the wiki.** The sign-in page and the
  footer of every dashboard page have a link to the wiki pages that explain what the bot does
  and how to set it up.

## [Unreleased] - 2026-12-04 (announcement channels)

### Changed
- **The log channel can be an Announcement channel.** Admins can now pick a server's
  Announcement channel as the Log Channel, in `/admin panel` and on the dashboard. Before, that
  picker listed text channels only.

## [Unreleased] - 2026-11-28 (admin panel pickers)

### Fixed
- **A role or channel picker in the admin panel opens even when more are saved than it can show.**
  It used to fail to open; it now stretches to fit what is saved, so you can keep the list or
  shorten it.

## [Unreleased] - 2026-11-28 (dashboard sign-in limits)

### Fixed
- **The dashboard's sign-in limits count each visitor properly.** Behind our network tunnel the
  dashboard could be fooled about who was signing in, so the limits on repeated tries were easy to
  dodge. It now reads the visitor's real address, and the dashboard's activity log records it too.

## [Unreleased] - 2026-11-22 (long messages)

### Fixed
- **Long messages are copied again.** A rule on its default settings skipped any message longer
  than 2000 characters, so a Nitro member's longer message (up to 4000) was quietly never
  copied. New rules now copy up to 4000 characters, the most Discord allows, and the dashboard's
  "Longest message to copy" goes up to 4000. Existing rules on the old default are moved to 4000
  as well; rules where you set a lower limit keep it.

## [Unreleased] - 2026-11-21 (status page, safer dashboard rules and settings)

### Added
- **Stygian Relay and its dashboard can report their status to the public status page.** Each one
  checks itself every 30 seconds and reports whether it is online, how fast it is responding, and
  in plain words what is wrong when something is: not connected to Discord, database unavailable,
  or sign-in unavailable on the dashboard. If either one stops reporting, the page marks it down.
  The bot and the dashboard report separately, so a problem with one never makes the other look
  down.

### Fixed
- **@everyone can never open the admin panel.** If @everyone had been saved as the Manager
  Role before it was refused, every member of the server could open the full admin panel. It
  now grants nothing; members with Manage Server or Administrator and a real Manager Role are
  not affected.
- **Announcement channels can be used in rules on the dashboard.** The Discord admin panel let you
  forward from and into announcement channels, but the dashboard rule editor only listed text
  channels, so a rule set up in Discord showed its announcement channel as "not set". Both ends of
  a rule now offer text and announcement channels, exactly like the panel.
- **A rule can only watch, and copy into, your own server's channels.** The dashboard now checks a
  newly picked channel to watch, and a newly picked destination in your own server, against your
  server's channel list. If it cannot read that list from Discord right now, it asks you to try
  again in a moment instead of saving a channel it could not check. A channel that is not a text or
  announcement channel is refused too. Rules that copy into another server work as before: that
  server still has to allow yours in its cross-server allowlist. The dashboard now also always
  checks that the destination channel really is in that other server, and asks you to try again
  in a moment when it cannot read that server's channel list, instead of saving it unchecked.
- **@everyone and integration roles can no longer be the Manager Role.** The Manager Role gives
  full access to the bot's settings, so @everyone would have handed that to every member, and a
  role an integration gives out (a bot role, Server Booster, a subscription role) would have
  handed it to whoever the integration picks. Both the dashboard and the Discord admin panel now
  refuse them and say why.
- **A role from another server is refused.** The dashboard now checks a newly picked manager role,
  and newly added roles in a rule's "whose messages" lists, against your server's roles, and says
  plainly when one is not yours.
- **Roles saved on a rule are no longer dropped by accident.** If a rule listed a role the
  dashboard could not show, ticking any other role box quietly removed it. It now stays in the list
  until you untick it.
- **The log channel on the dashboard takes text channels only, the same as in Discord.**
- **The cross-server allowlist can no longer grow too long for the Discord admin panel.** A very
  long list saved on the dashboard stopped the Inbound Forward Allowlist screen in Discord from
  opening. The dashboard now refuses a list longer than that screen can hold. A list you saved
  earlier that is already longer still saves, and you can always remove servers from it.

## [Unreleased] - 2026-11-21 (support server link, sign-in security)

### Fixed
- **The log channel has to be in your own server.** The dashboard accepted a channel from another
  server as the log channel, and the bot would then post rule and premium notices there. It now
  refuses such a channel, and the bot never posts a notice outside the server it belongs to.
- **Nobody can sign you in to the dashboard as someone else.** A login link started by another
  person could finish in your browser and sign you in on their account. A login now only finishes
  in the browser that started it.
- **Other websites can no longer sign you out.** Logging out of the dashboard now only happens when
  you press Log out.
- **The support server link works again.** The link on the Support Server button in `/help` and in the
  "report it in the support server" line of an error message pointed at an invite that has been
  replaced. It now takes you to the support server, with the Stygian Relay role, as before.

## [Unreleased] - 2026-11-19 (support button in /help)

### Added
- **`/help` now has a Support Server button.** It sits next to the Dashboard button on every
  help page and takes you straight into our support server.

## [Unreleased] - 2026-11-07 (support server links)

### Changed
- **Error messages now link straight to our support server.** When something breaks
  unexpectedly in a command, the help menu, the admin panel or the dashboard, the message now
  ends with a link to the Empires Support server, so you know where to report it. Joining
  through that link gives you the Stygian Relay role, so the team knows which bot you mean.
  Ordinary refusals (a missing permission, a rule limit, a cooldown) do not carry the link.

### Fixed
- **A command that fails now always answers you.** If something went wrong inside a command
  such as `/premium status`, you used to get no reply at all. You now get a short private
  message saying it did not go through.
- **The support server link in our README works again.** It pointed at an old invite that
  no longer exists.

## [Unreleased] - 2026-09-26 (invite link)

### Changed
- **The dashboard's "add the bot" button asks for exactly the permissions the bot needs.**
  It now uses the bot's own install settings from Discord, so it always matches what is set there.

## [Unreleased] - 2026-09-21 (back link returns where you came from)

### Changed
- **The back link on the dashboard's admin pages now takes you back to where you came
  from.** Open Settings, Forwarding rules, Analytics, Plan or Change history from a server's
  overview and the link reads "Overview" and returns you to that server's overview, even
  after moving between the admin tabs or opening and saving a rule. Open them from Manage
  and it still returns you to your servers.

## [Unreleased] - 2026-09-13 (walk review fixes)

### Fixed
- **Long forwarded messages keep their line breaks.** A message too long for one copy used
  to arrive as one run-on line, with the whole first part shrunk to small grey text. Each
  part now keeps its lines and its quote.
- **"Match whole words only" works on real sentences.** "giveaway!" now matches
  "giveaway", and a phrase such as "free games" matches as a phrase. Before, a word next to
  punctuation never matched and a phrase could never match at all.
- **Stickers are copied.** A rule with Stickers turned on now sends the sticker itself in
  the same server, and links the sticker's image when copying into another server.
- **"Copy embeds" does something.** Turning it off now hides the link previews on the copy.
- **A message no rule would forward no longer counts against your limits.** It used to use
  up the rate limit, trigger the "daily limit reached" notice and show up as blocked, even
  though no rule wanted it.
- **Forwarded copies never ping anyone.** A mention in a copied message shows the name
  without notifying that member, who may not even be in the destination server.
- **A copy with nothing left to post is skipped** instead of posting a misleading "content
  omitted due to size limits" notice.
- **The dashboard's forwarding switch and the Discord panel's switch are now the same
  switch.** They used to be two different settings, so turning forwarding off in one could
  leave the other still saying On (or say Off while messages kept being copied).
- **Only members with Manage Server can change the Manager Role**, in the panel and on the
  dashboard. A member who held only the Manager Role could hand it to another role or
  remove it.
- **The dashboard now refuses rules and log channels the Discord panel refuses:** the same
  channel twice, a channel the bot cannot see or post in, or a server that has not allowed
  forwards from yours. Those used to save and then forward nothing.
- **The Discord rule wizard checks that I can see the channel you pick to watch.** A rule
  on a channel I could not read used to save and never forward anything.
- **A channel the wizard refused can be picked again** once its permissions are fixed.
- **The Forwarding Rules list and the Premium section in the panel show their live
  summaries** (active rules, today's count, your plan and limits) instead of a fixed line.
- **Each panel change appears once in Change history**, with who made it, and every panel
  and bot action now reads as a sentence. Rules deleted in the panel and rules paused by the
  bot are listed under Forwarding rules.
- **A rule the bot switches off after repeated failures is recorded in Change history**, and
  its log channel notice now says to resume it from the dashboard (the panel cannot).
- **/premium status no longer says "Premium Active" after premium has ended**, and it only
  works inside a server.
- **Premium granted or removed by the Empire of Shadows team is posted to your log channel.**
- **The limits shown everywhere are the limits the bot enforces.** The login page, Plan page
  and code fallbacks said 3 rules and 100 messages a day free (20 and 5,000 premium); the
  bot actually allows 15 and 500 (40 and 5,000).
- **The rules page shows how much every rule carried**, not just the busiest six.
- **Member ID boxes in the rule editor accept commas and spaces as you type.**
- **Signing in from a link returns you to that page** instead of the dashboard home.
- **The bot's status rotates through all its activities** instead of mostly "playing", and
  keeps its activity after a reconnect.
- **The welcome message picks a channel where it can actually be shown.**
- **Error reports reach the bot owner by email again.** The report template was cut off, so
  every email failed.
- **Both health checks report a database outage.**

### Changed
- **Wording fixed across /help, the setup guide, the dashboard and the privacy policy.**
  Forwarding is on for a new server, the notice switch is the Daily Limit Notice, a burst
  of messages is cut back rather than queued, and premium is not on sale yet. The privacy
  policy now says that removing the bot deletes the server's settings and rules straight
  away.

## [Unreleased] - 2026-08-31 (one address per server, and clearer menu names)

### Changed
- **Every server now has its own page with its own web address.** Choosing a server on the
  dashboard used to keep you on the same page and only tack the server onto the end of the
  address; now it opens that server's own Overview page, so you can bookmark it, share it,
  reload it and use your browser's back button on it like any other page. Links you saved
  the old way still work and land on the same server's Overview.
- **The dashboard home is now the server list plus everything relay carries for you.** It
  shows where your messages go across every server at once, rather than making you pick one
  server before it says anything.
- **A row of tabs is on every server page from the moment you open it.** Before, you had to
  leave the home page before any way of moving around a server appeared. Back to your
  servers, the server's Overview, and its Settings if you manage it, are all one click away
  now.
- **The management pages have their own tabs.** Settings, Forwarding rules, Analytics, Plan
  and Change history each link straight to the others, so changing a rule and then checking
  what it carried no longer means going back to the start.
- **The top menu says "Dashboard" and "Manage".** They used to be "Servers" and "Settings",
  and "Settings" appeared twice on some pages meaning two different things. Both go exactly
  where they always did.

## [Unreleased] - 2026-08-28 (tidier setup guide)

### Fixed
- **The admin panel's setup guide no longer shows a stray gap under its numbered sections.**
  Discord was treating the bold section numbers as the start of a list and adding extra
  space after each one; the guide now reads as one tidy block.

## [Unreleased] - 2026-08-26 (rules that cannot deliver speak up)

### Fixed
- **Creating or editing a forwarding rule now checks that I can actually deliver everything
  to the destination channel, not just that I can talk there.** Attachments, link previews
  and long messages that arrive in several parts each need their own permission, and a
  channel that was missing one used to be accepted anyway - the rule then worked only
  halfway, quietly, with pieces of every message going missing. The wizard now refuses that
  channel up front and names exactly which permission is missing, and the cross-server
  channel list no longer offers channels it would only turn around and reject.
- **A rule whose destination I lose permission to post in now switches itself off and posts
  a notice in your log channel.** Before, that rule dropped every single message for as long
  as it existed and nothing anywhere said so. Now the failures are counted like any other
  broken rule: after enough of them in a row the rule is deactivated and you get told which
  one and why, so you can fix the permission and turn it back on.
- **When I lose permission to re-read messages in a source channel, that now shows up in the
  logs.** Messages containing links were being silently discarded there.

- **The Add Rule wizard in the admin panel no longer freezes after you pick the source
  channel.** Moving to the destination step could take longer than Discord allows a button
  or menu click to wait, and when it did the wizard silently stopped responding and you had
  to close the panel and start over. It now answers the click immediately and finishes
  loading in the background.

### Changed
- **The old Error Notifications toggle is now called Daily Limit Notice, and is described by
  what it actually does.** It said it covered forwarding errors and rate-limit hits; the only
  notice it has ever controlled is the one telling you your server has hit its daily
  forwarding limit, so that is what it is named and says now. The behaviour is unchanged.

### Added
- **The wizard now tells you about the wait instead of sitting silent.** After you pick the
  source channel, a notice explains it is checking which other servers can receive forwards
  from yours and that this can take about 10 seconds. The notice disappears on its own when
  the next step appears, and you only see it when there are other servers to check.

## [Unreleased] - 2026-08-24 (login page layout)

### Fixed
- **Logging in on the relay dashboard now brings you back to the relay dashboard.** It used
  to drop you on TheCodex's dashboard after the Discord sign-in, because the sign-in was
  configured to return there. (Your login still counted everywhere - one login covers every
  Empire of Shadows dashboard - you just landed on the wrong site.)
- **The "What Stygian Relay does" section on the dashboard login page is centered again.**
  It sat pushed to the left while everything above it was centered.

## [Unreleased] - 2026-08-24 (Forwarding Rules opens straight into your rules)

### Changed
- **Opening Forwarding Rules in the admin panel now takes you straight to your rules.**
  The list is right there, with an **Add Rule** button beside the paging controls - no more
  picking "Manage Rules" or "Add Rule" from a dropdown first. Everything else works as
  before: the live rule summary on the main menu, deleting from the list, and the create
  wizard itself are unchanged.

## [Unreleased] - 2026-08-24 (honest answers in the rules pages and change history)

### Fixed
- **Turning a rule back on when your server is at its rule limit now says so.** It used to
  answer "Rule not found" for a rule that was right there on the page; now it tells you the
  active-rule limit is reached, the same way creating one too many always has.
- **Rule changes made from Discord's admin panel now show up under the "Forwarding rules"
  filter in Change history.** They were being filed under a different label, so that filter
  quietly hid every change made from inside Discord. Older entries keep their old label.
- **The Change history filter no longer offers "Server" and "System"** - no change was ever
  recorded under either, so picking them always showed an empty page.
- **Error messages for invalid form input are readable now.** Some validation errors used to
  render as raw data instead of a sentence naming the field and the problem.

## [Unreleased] - 2026-08-24 (picking a log channel checks what the bot needs)

### Changed
- **Choosing a Log Channel in the admin panel now checks every permission the bot really
  needs there.** The bot posts notices to that channel on its own - when a forwarding rule
  is switched off after repeated failures, and when premium changes - and those notices are
  embeds. Before, picking a channel where the bot could not post or embed looked fine and
  the notices just silently never arrived; now the panel names the exact missing permission
  the moment you pick the channel.

## [Unreleased] - 2026-08-22 (admin panel pickers)

### Changed
- **A refused pick in the admin panel no longer stays selected.** When a channel, role or
  option is turned down (wrong permissions, a role the bot cannot manage, an invalid choice),
  the picker now resets to what is actually saved, so you can pick again straight away instead
  of having to choose something else first.
- **Creating a role from the admin panel now reminds you where it landed.** Discord puts a new
  role at the bottom of the role list; the confirmation says so and points you to Server
  Settings -> Roles if it needs to sit higher.

## [Unreleased] - 2026-08-19 (prefix and suffix now work)

### Fixed
- **Pressing Escape no longer closes a confirmation box while the action is already running.**
  When you confirm something destructive, the Cancel button greys out and clicking outside the
  box does nothing, because by then there is nothing left to call off. Escape ignored that and
  closed the box anyway, so the action carried on out of sight and it looked like you had
  stopped it. Escape now behaves like the other two, and still closes the box normally before
  you confirm.

### Added
- **Your rule's prefix and suffix are now actually added to forwarded copies.** Both settings
  have been on the rule editor for a while but nothing was done with them. Now the prefix is
  posted on its own line above the copy and the suffix on its own line below it, outside the
  quoted block, so they read as your words rather than as something the original author wrote.
  Leave either one empty to skip it.
- **Worth checking before this goes live:** if you already typed a prefix or a suffix into a rule
  at any point, it was saved even though nothing showed it, and it will start appearing on every
  message that rule copies. Open the rule and clear the box if you do not want it.

### Note
- The **Style** setting is still saved without being used - every copy is posted in the quoted
  style regardless of what you pick. The rule editor and the Discord setup screen both say so.

### Changed
- **The "Members who opted out" figure is gone from the rules page.** It counted everyone who
  had asked Stygian Relay to skip their messages across every server the bot runs in, not just
  yours, so it could never tell you anything about your own server. It said as much, but a number
  you cannot act on is worse than no number. Nothing about opting out itself has changed - members
  can still ask relay to skip their messages, and those messages are still skipped by every rule.
- **Members are told this plainly.** The privacy page used to say a server admin could see how
  many members of their server had opted out. That was never what admins actually saw, and now
  admins see no count at all, so the page says so.

## [Unreleased] - 2026-08-17 (rule summary honesty)

### Fixed
- **The rule summary no longer claims a prefix, suffix or style is being applied when it is not.**
  When you set up a forwarding rule, the summary listed things like "Prefix: hello" and
  "Style: Component v2" as though your forwarded copies were being changed that way. They were
  not - relay saves those three settings but always posts copies in its normal quoted style. The
  summary now says they are saved but not applied yet, so what you see matches what actually
  happens. The dashboard's rule editor already said this; the Discord setup screen did not.

## [Unreleased] - 2026-08-17 (where your messages go)

### Fixed
- **A route that blocks you no longer says it carries your messages.** Your privacy page works
  out which routes copy your messages by checking your roles. When that check could not be
  completed - a brief Discord problem, usually - the page treated it as "you have no roles",
  which meant a rule set up to exclude a role stopped recognising you and the page told you your
  messages were being copied when they were not. It now says "could not check" for those routes
  instead of guessing, tells you why, and the count at the top no longer includes them as
  answered either way. Routes that filter by name rather than by role were never affected and
  still give you a straight answer.

## [Unreleased] - 2026-08-17 (dashboard charts and sign-in)

### Fixed
- **Dates under the bar charts no longer overlap.** On a narrow screen, or when a chart covered a
  lot of days, the labels along the bottom could print on top of one another and become
  unreadable. The chart now shows as many labels as genuinely fit the space, and always keeps the
  first and the last so you can see the range at a glance.
- **A brief Discord outage no longer keeps you locked out of the dashboard for a full minute.**
  When Discord could not be reached to confirm your roles, the dashboard remembered that failure
  for 60 seconds, so you stayed shut out even after Discord had come back. It now tries again
  within about 10 seconds.
- **The same applies to a server admin.** The check that confirms you manage this server had the
  same problem and it locked out harder: one failed reply shut every admin of that server out for
  a full minute. It now retries after about ten seconds.
- **The dashboard no longer creeps up in memory the longer it runs.** Two internal lookup caches
  never cleared out entries that had gone stale.

## [Unreleased] - 2026-08-17

### Fixed
- **Buttons that are switched off no longer light up when you point at them.** A greyed-out
  button on the dashboard still brightened as though you could press it, which made it look
  available when it was not. It now stays quiet until it is actually usable.

## [Unreleased] - 2026-08-15

### Changed
- **The bot now asks Discord for far less information about your server.** It used to receive a
  broad default feed of events - reactions, typing, voice activity, invites, scheduled events and
  more - none of which it ever used. It now receives only what forwarding actually needs: your
  server's channels and roles, and the messages in them. It also no longer asks for the server
  member list, which is a permission Discord treats as sensitive.

### Fixed
- **The "Join the server" link on forwarded messages worked again.** The invite in the small
  footer line added to messages forwarded from free servers had expired, so anyone who clicked it
  got an error. It now points at the permanent invite.
- **Help now shows the admin section to everyone who can actually use it.** A member given the
  Manager Role could open and use the entire `/admin` panel, but `/help` still hid the admin page
  from them unless they also had Manage Server.
- **The admin panel no longer fails to open a menu when a summary line gets long.** If a
  dropdown entry's summary grew past what Discord allows - for example a setting listing
  many roles or channels - the whole screen failed with an error instead of showing. Long summaries now switch to a
  compact form such as "12 roles assigned" - the full list still appears in the text right
  above - and the menu always opens.

## [Unreleased] - 2026-08-13

### Fixed
- On phones, the server panel on the settings hub now shows its close button and its server
  icon in full instead of cutting them off at the panel's rounded edge, and the close button
  stays put while you scroll the panel.

### Changed
- **Changes made on the dashboard now show up in the change history.** Editing a server's
  settings, or creating, editing, pausing or deleting a rule from the website, recorded
  nothing at all - only the same actions done from the `/admin` panel in Discord were written
  down. A server run entirely from the website had a change history that looked months out of
  date. Both now record, with the name of the person who made the change, not just their ID.
- **The change history is readable.** It used to be a table with a column of raw ID numbers and
  a column of truncated code. Every entry is now a sentence saying who did what, and you can
  filter by person as well as by area, with a panel summarising what has been changing.
- **The privacy policy says what forwarding actually does.** It now states that a forwarded copy
  republishes your display name and what you wrote into another channel, which can be in a
  different server; that the relay keeps a reference to your original message - its ID and its
  channel, not its text - for 90 days; and exactly what survives if the bot is removed from a
  server, with the real retention periods, replacing a vague line about things possibly being
  cleaned up.
- **The terms of service are published** rather than draft, and now say what a member can do
  about forwarded content rather than only what they are responsible for.
- **The sign-in page explains what the bot does** before you sign in, with the real free-tier
  limits, and links to the two ecosystem dashboards that were missing from the list.
- **The dashboard now opens on a page that tells you whether the relay is actually working.**
  Signing in used to give you a grid of server tiles leading to another grid of link tiles, and
  neither of them said anything about what the bot was doing. Picking a server now lands you
  straight on that server's page: a row of cards saying which parts are on, which need setting up
  and which are off; how many messages have been forwarded over the last month, drawn as a chart;
  how much of today's allowance is left and when the last message went through; your routes with
  the channels they connect and how much each one carried; what was blocked and why; how the
  server is set up; and what your plan allows. Switching servers is now a picker at the top of the
  page instead of going back to a list.
- **Settings have been rebuilt as one page with a proper menu.** The old settings page was four
  boxes asking you to paste in ID numbers. It is now a list of areas down the side - Forwarding,
  Cross-server, Activity log, Who can manage - with one area open at a time, a plain-English
  explanation of what it does, and a panel on the right showing what that area is doing right now.
  The log channel and the manager role are chosen from a dropdown of your server's real channels
  and roles instead of being typed in as ID numbers, so a mistyped digit can no longer quietly
  point the bot at nothing. Every setting that was there before is still there and still does the
  same thing, and anything you had already set is kept.
- **The Settings link in the top bar now goes somewhere.** It used to bounce you back to the
  server list. It now opens a view of every server you manage as a connected web, where picking
  one brings up its overview, rules, settings and analytics.

### Added
- **You can now tell Stygian Relay to leave your messages alone.** There is a new Privacy page
  on the dashboard, open to anyone who signs in - you do not need to run a server or hold any
  permission to use it. Two switches: one stops your messages being copied anywhere at all, and
  one keeps your name off the copies while still letting them through. Both apply in every
  server the bot is in, not just one, and take effect within about a minute. A member's choice
  wins over a server's settings, so if a rule is set to show the author and you have asked us
  not to, your name is left off. Copies that were already posted stay where they are - those
  are ordinary Discord messages in someone else's channel now, and the bot cannot delete them,
  which the page says plainly rather than pretending otherwise.
- **You can see where your own messages go.** Signing in now shows you, for each of your
  servers, which channels are being copied into which - including when a copy leaves for a
  different server, and which server that is - and whether each of those routes actually
  carries your messages or skips you. This used to be invisible unless you ran the server.
  Members with no permissions used to get a completely blank dashboard; they now get this.
- **You can download or delete what the relay holds about you.** The same Privacy page has an
  export button and a delete button, either for one server or all of them. The download is
  small, and the page explains why instead of leaving you wondering: the relay forwards
  messages, it does not keep them. Deleting takes your name out of every forwarding rule, and
  the page warns you before you confirm that this changes what those servers relay - a rule
  that was blocking you stops blocking you.
- **Server admins can see how many people have opted out.** The rules page shows a count, and
  only a count - never who. It is there so a forwarded conversation with gaps in it has an
  explanation other than "the bot is broken".
- **The rules page shows what each rule is actually doing.** Instead of a table of ID numbers,
  each rule is now a card showing the two channels it connects, whether it leaves the server,
  how many messages it carried in the last month, when it was created and when it was last
  edited, with a dot for whether it is running. Deleting a rule now asks you properly, in a
  dialog that explains what happens, rather than the browser's bare pop-up.
- **The rule editor now covers everything a rule can do.** Which kinds of message get copied,
  words a message must or must not contain, how long a message may be, whether matching cares
  about capital letters or whole words, whether the copy shows the author, and whether
  attachments and embeds come with it. All of this could previously only be changed from the
  `/admin` panel in Discord. Channels and roles are chosen from your server's real lists, and a
  panel on the right says in plain words what the rule you are editing will do.
- **The analytics page gained four things:** which channels the messages land in (not just
  which they come from), which day of the week is busiest, how many copies leave your server
  versus stay in it, and a sentence explaining why the forwarded total can be bigger than the
  number of messages people actually posted.
- **The plan page now tells you whether you need to upgrade.** It shows your rules and today's
  messages against your actual limits, a free-versus-premium comparison using the real numbers
  the bot enforces, and how many messages the daily cap has actually cost you in the last
  month.
- **Error notices can now be switched on and off from the dashboard.** This is the short message
  the bot posts in a channel when it has to stop forwarding because the daily limit was reached.
  It was already available in the `/admin` panel in Discord; it is now on the dashboard's
  Forwarding page too, so both places offer the same switches.

### Fixed
- **The dashboard no longer struggles on a phone.** Every page was checked at phone width and now
  stacks into a single readable column with nothing running off the side of the screen. On a
  narrow screen the server web's detail panel slides up from the bottom instead of being squeezed
  into the side.

## [Unreleased] - 2026-08-07

### Changed
- **The bot no longer asks for the Manage Webhooks permission.** The invite link and the setup
  guide used to request Manage Webhooks for a planned option to forward messages under a custom
  name and avatar. That option was never actually built - forwarded messages have always been
  posted by the bot itself in the quoted style you see today - so the permission did nothing
  except make the invite ask for more than the bot needs. New invites now request only the
  permissions forwarding really uses. Servers that already invited the bot do not need to do
  anything, though you can safely revoke Manage Webhooks from the bot's role if it has it.

### Added
- **There is now an About page explaining the whole project.** The dashboard's login page and
  the footer on every page link to a new About page for Empire of Shadows: what each of the six
  bots does, how they fit together, and why the project is built as separate bots instead of one
  big one. Handy if you have just found one of the bots and want to know what the rest of it is.

## [Unreleased] - 2026-08-06

### Changed
- **The Manager Role is now described for what it actually does.** Nothing about who can get in
  has changed: the `/admin` panel and the web dashboard are open to anyone with Manage Server or
  Administrator, plus anyone holding the Manager Role you pick - and the Manager Role has always
  given that person the whole panel, exactly the same as an admin. The setup guide used to call it
  access "without full admin", which read as a limited, moderator-style tier that never existed.
  The setup guide and the Manager Role description now say plainly that it hands out full panel
  access without granting Manage Server, so you know what you are giving away before you set it.
  There is no moderator tier on this bot, and the leftover moderator wiring behind the scenes has
  been cleared out.

## [Unreleased] - 2026-08-05

### Added
- **Create roles and channels straight from the picker.** Every role and channel picker in the
  admin panel now carries a Create button: type a name and the new role or channel is created and
  selected in one step, without leaving the panel. The button first checks that the bot itself is
  allowed to create it and tells you which permission is missing instead of failing afterwards.
  Text channel names follow Discord's rules (lowercase letters, digits and dashes), and a rejected
  name comes back with a Try Again button that keeps what you typed.
- **Pick a category when creating a channel.** The Create Channel button in the admin panel now
  lets you choose which category the new channel goes under - or leave the picker empty to create
  it at the top of the channel list. If something goes wrong, Try Again keeps both the name you
  typed and the category you picked.

## [Unreleased] - 2026-08-02

### Added
- **A `/help` command.** Until now there was no way to ask the bot what it does. `/help` opens a
  private panel only you can see, with a dropdown to move between pages: an overview of what
  message forwarding is and what you will notice as a member, a page explaining how forwarding
  rules decide which messages get copied (message types, keyword and author filters, per-server
  limits, forwarding into another server, and what happens when a rule breaks), and - for anyone
  who can manage the server - a page covering the `/admin` panel, `/premium status`, first-time
  setup, and the web dashboard. The admin page is hidden from members who cannot use it. There is
  a button straight to the dashboard and a Close button.

## [Unreleased] - 2026-08-01

### Changed
- **The login screen now tells you what you are agreeing to.** It previously said nothing about
  privacy at all. Because one Empire of Shadows login signs you in to every bot dashboard, signing
  in now points you to a single combined Empire of Shadows privacy policy covering every bot,
  dashboard and tool, with Stygian Relay's own privacy page linked alongside it for the detail
  specific to this bot.

### Fixed
- **The privacy page now describes the forwarding records accurately.** It said the bot kept only
  aggregate counts of how many messages had been forwarded. It actually keeps one record per
  forwarded message - which rule ran, the channels involved, the ID of the original message,
  whether it worked and when. Those records still contain no message text and do not name the
  author, and forwarded messages themselves are never stored, but the page now says what is really
  kept rather than understating it. It also now gives the real retention periods: delivery records
  are deleted automatically after 90 days and the settings audit log after 365 days.

## [Unreleased] - 2026-07-26

### Fixed
- The `/admin` panel's setup progress was counting things you cannot actually configure. Buttons
  that only run an action - such as **Add Rule** under Forwarding Rules - were being added to each
  category's "X of Y configured" total, so a category could never read as finished no matter how
  much you set up. Only real settings count now, and a category that holds nothing but action
  screens just shows its name instead of a meaningless total.
- A list you had not put anything in yet was being counted as configured. An empty list now
  correctly reads as still needing setup.

## [Unreleased] - 2026-07-23

### Changed
- The dashboard now keeps a readable activity log. Every settings change, sign-in and rejected
  request is recorded with who did it, which server it was for, whether it worked and how long
  it took - so an admin can look back and see what happened. Ordinary page loads stay out of the
  log unless you ask for them (set `DASHBOARD_LOG_READS=1`).
- The dashboard had been running with debug logging left on, which buried anything useful under
  a constant stream of internal chatter. It now logs at the normal level, to both the console and
  a rotating file under `logs/`. Set `LOG_LEVEL=DEBUG` if you ever need the extra detail back.

### Fixed
- In the `/admin` panel, changing a setting that opens a text box saved your value but then
  errored out instead of taking you back to the menu, and the panel stopped responding. It
  now returns you to the menu with the new value showing.
- The **Privacy Policy** link in the footer was the same grey as the text next to it, so it
  did not look clickable. Footer links are now brighter and underline when you hover or tab
  to them, and links elsewhere on the dashboard use a lighter, easier-to-read violet.

## [Unreleased] - 2026-07-20

### Fixed
- Forwarding rules created from the web dashboard now actually forward messages. Rules made on the dashboard were saved without any message types turned on, so they silently forwarded nothing. New dashboard rules now start with text, media, links, embeds, and files enabled (stickers off), matching rules made through the `/admin` panel. Existing dashboard-made rules are repaired automatically - the bot fills in the missing settings the first time it reads them, so they start forwarding without anyone having to re-open or re-create them.
- Turning a disabled forwarding rule back on now counts against your server's rule limit, the same as making a new one. Previously the limit could be sidestepped by disabling a rule, creating another, then re-enabling the first - so a server could end up with more active rules than its plan allows.

### Changed
- Removed the old `/setup` and `/forward` setup wizard. It had stopped being reachable - none of its commands were actually registered - but the welcome message and the bot's status still pointed people to it. The welcome message and rotating status now point to `/admin` and the web dashboard, which are the real ways to set up and manage forwarding.

### Removed
- Cleaned out the unused setup-wizard code (about 3,000 lines) that no longer had any way to run. Rule setup and management are handled by the `/admin` panel and the web dashboard.
