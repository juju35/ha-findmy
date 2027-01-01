# Changelog

## 1.2.0 - 2027-01-01

### Features
- New option **Ignore positions less accurate than** (off by default), for iCloud and Find My network accounts: a position that is off by kilometres no longer moves a device, nor makes it arrive home by mistake; the last accurate one is kept.
- iCloud sign-in: when the verification code does not come, leave the field empty to get a **new code**, or to get it **by text message**.
- Several iCloud accounts: a device listed by two of them (its own account and the family of another) is added once, by the first account that has it, and moves to the other one when that account no longer lists it.

### Fixes
- What an account learnt in the last 30 seconds (positions, keys, session) is no longer lost when it is reloaded.
- iCloud sign-in: a mistyped code from a trusted device says *Wrong or expired verification code* instead of *Apple could not be reached*.
- iCloud accounts: reloading or removing an account (after a change of options or a new sign-in) works again with the latest release of the iCloud library; it failed until Home Assistant was restarted.
- iCloud accounts: an outage of Apple's sign-in is no longer taken for a wrong password, which asked to sign in again for nothing.
- iCloud accounts: while Apple's sign-in is unavailable, the attempts are spaced out (1, 5, 15, 30, 60, then 120 minutes), across restarts too, so that they do not get the account blocked; the **Refresh** button tries at once.
- iCloud accounts: a sign-in Apple refuses as suspicious and a locked account have their own message, instead of *Wrong Apple Account or password*.
- iCloud devices: the 0 % battery iCloud sends for a device it cannot reach is ignored, and the last known level kept: no more false low battery.
- iCloud devices: the 0, 0 position iCloud sends for a device without one is ignored.

## 1.1.4 - 2026-12-26

### Fixes
- Find My network accounts: the sign-in requests name the program that signs in, with the built-in anisette as with a server. Since December 25, Apple has been reported to refuse a right password without it, with *Your account information was entered incorrectly* (#27).

## 1.1.3 - 2026-12-26

### Fixes
- Find My network accounts: with an anisette server, the sign-in requests also carry the machine id in their headers: HTTP 503 answers from Apple have been reported to stop with it.
- Find My network accounts: when Apple fails or refuses the sign-in after an accepted verification code, the form says so with the reason, instead of *Wrong or expired verification code* or an unknown error.
- Find My network accounts: when Apple refuses the saved password while fetching the positions, Home Assistant asks to sign in again instead of reporting an unexpected error.
- A failed sign-in through an anisette server no longer advises to set one.

## 1.1.2 - 2026-12-24

### Fixes
- The `findmy` library is installed in the version tested with the integration.

## 1.1.1 - 2026-12-22

### Fixes
- Find My network accounts: with an anisette server, the sign-in and the fetches now carry the whole identity of the machine the server emulates (user, device, routing, model and system) instead of a made-up one that Apple can refuse; accounts already signed in keep the identity they have (#15).
- Find My network accounts: a request for a verification code that does not name the method is recognised when signing in through an anisette server.
- An anisette server that answers without anisette data is reported as such in the form.
- The *environment mismatch (-29003)* message says that the anisette server must emulate a Mac: Apple refuses the Android-based ones too.

## 1.1.0 - 2026-12-13

### Features
- New icon, in the shared style of the ha-* integrations: a rounded tile in the colour of its family, a white pictogram that says what it does and a round badge for the detail (mdi:map-marker-radius + mdi:tag).

## 1.0.6 - 2026-11-30

### Fixes
- Find My network sign-in: when Apple rejects the locally generated anisette device with *possible environment mismatch (-29003)*, the form now says that waiting or retrying will not help and points to an anisette server under Advanced options, instead of the generic advice to wait an hour (#15).

## 1.0.5 - 2026-11-25

### Fixes
- Find My network accounts: when Apple refuses to register the device of the anisette generated here (the sign-in failed with `KeyError: 'ptm'`), the form says so with Apple's own status and suggests an anisette server; Apple's libraries are no longer downloaded again for nothing.

## 1.0.4 - 2026-11-25

### Fixes
- Find My network accounts: when the anisette generated here fails with the Apple libraries it saved (a damaged file fails every sign-in before Apple is asked), the file is removed and the sign-in tried once more with a fresh download.

## 1.0.3 - 2026-11-25

### Fixes
- Find My network accounts: a sign-in that fails in an unexpected way (the anisette engine that runs here, an answer from Apple that cannot be read) no longer ends the form without a word in the log. The form shows the reason and the error is logged with its traceback.

## 1.0.2 - 2026-11-25

### Fixes
- Find My network accounts: when Apple refuses the sign-in, its own message is shown (and logged) instead of always "Wrong Apple Account or password" — Apple gives that refusal for a device it does not trust, too many attempts or a locked account too, with the right password

## 1.0.1 - 2026-11-23

### Fixes
- Accessories: the Mac's encrypted `.record` files, given alone or in a zip, are recognised and reported as still encrypted instead of being ignored or called invalid
- README: the real location of the Find My data on recent macOS releases, and the decryption step needed before importing

## 1.0.0 - 2026-11-23

### Features
- iCloud accounts: iPhone, iPad, Mac, Apple Watch and AirPods (and the family's devices) with their position, battery, charging, status and Lost Mode; **Play sound** button and the `findmy.play_sound`, `findmy.display_message` and `findmy.lost_mode` actions.
- Find My network accounts: AirTags and Find My accessories with their position, battery state and last seen time; accessories are sub-entries of their account, imported from a zip of the exported Find My data (all at once, with names and key alignment), a `.plist`, a `.json` or a static key.
- Verification codes by trusted device or text message; re-authentication of the account as soon as Apple ends its session, accessories kept.
- Positions, batteries, key alignment and key-chain checkpoints saved across restarts; entities never turn unavailable on a failed fetch, a **Fetch problem** sensor says so.
- Find My network fetches run on their own event loop, off Home Assistant's: no freeze while keys are derived and reports decrypted.
- `findmy.refresh` action and **Refresh** button, limited to keep the account clear of Apple's throttling; diagnostics with the account, keys and positions redacted.
- 23 languages.
