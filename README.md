# MatchBox™ for *FIRST®* Tech Challenge

MatchBox is a standalone application that integrates with OBS and the *FIRST®* Tech Challenge scoring system to provide:
- Automatic setup of scenes in OBS, including the *FIRST®* Tech Challenge scoring overlay
- Automatic real-time scene switching based on field events
- Fully automatic match video clipping
- Local web interface for easy access to match clips
- Automatic video upload
  - Coming soon: Full integration with https://www.clipfarm.watch/

<img width="941" height="981" alt="image" src="https://github.com/user-attachments/assets/3fbc17b2-c916-47e9-88b6-03cd474c3b4e" />

> [!IMPORTANT]
> **MatchBox is (currently) an unofficial, community-ran project.  While we hope to someday have it become an official part of FTC, similar to FRC's Webcast Unit, currently MatchBox is entirely community-supported, so please do not bother *FIRST®* with any issues you may encounter.**
> 
> *FIRST®, FIRST® Robotics Competition, and FIRST® Tech Challenge, are registered trademarks of FIRST® (www.firstinspires.org) which is not overseeing, involved with, or responsible for this activity, product, or service.*

## Features

- **OBS Integration**: Automatically configures OBS scenes with the FTC scoring system overlay
  - No more messing around with broken chroma key setups, awkward scoring overlay configuration, etc.
- **Automatic Scene Switching**: Connects to FTC scoring system, and automatically switches OBS scenes based on active field
- **Match Video Processing**: Automatic match detection and splitting
  - Clips saved locally for immediate access
- **Local Web Interface**: Locally serves match clips for easy access by both teams and event staff, even when the events's external Wi-Fi may be slow, unreliable, or even non-existant
  - mDNS support for easy access (http://ftcvideo.local)
  - Perfect for anyone on the event network to review matches, even without a full internet connection
- **Full remote administration**: Set an instance password, and you can have your team connect to MatchBox from anywhere, whether across the room or across the whole world, as long as you have an internet connection
  - Set your own admin password to open the admin page from any device, here or through the relay. Use the same one on every MatchBox you run, and one password opens them all
- **Bitfocus Companion Integration**: Press Companion buttons and set Companion custom variables from the scoring system's match signals (preview, show match, match start, ...), so Stream Decks, tally lights, graphics, etc. can follow the match automatically
- **Music**: Plays background music from folders of MP3s (one folder per playlist). Rules switch playlists when the scoring system sends a message (for example walk-in music on match preview, silence at match start, between-match music when scores are posted), and the Music tab, the web admin or a Companion button switches it by hand (lunch, awards...). Playlists fade between each other and carry on where they left off
- **Robot Photos**: A phone-friendly page on the local web server for photographing robots. Photographers pick the team from the event's team list, backgrounds are removed automatically, and every photo is fitted onto the same size canvas and saved under its team number, ready to use in overlays and galleries. Optionally, each robot can be photographed twice: with red and with blue alliance signs
- **Clipping continues even if the internet doesn't**: Internet at the event dropped out?  No worries!  MatchBox handles match clipping locally, and will upload the clips whenever internet returns.  No more loosing match footage forever because the internet dropped out for a time; MatchBox only needs the local connection to the scoring system to keep clipping away.

<img width="941" height="997" alt="image" src="https://github.com/user-attachments/assets/4b4467ca-b73b-40d4-bd8b-269f168e7924" />

## Usage

### Setting up OBS
- Enable WebSocket server in OBS:
   - Tools > WebSocket Server Settings
   - Enable WebSocket server
   - Set a password
   - Note the port (usually 4455)

### Configuration
- Fill in the Connection Settings tab:
   - **Event Code**: Your FTC event code
   - **Scoring System Host**: Usually IP of scoring computer
   - **OBS WebSocket Password**: Set in OBS Tools > WebSocket Server Settings
- **Testing without a scoring system or OBS:** untick **Connect to the FTC scoring system** and/or **Connect to OBS** on the Connection Settings tab (CLI: `--no-scoring`, `--no-obs`). MatchBox then starts without them, so you can try the web pages, robot photos, Companion setup and so on. Without the scoring system there are no match events; without OBS there's no scene switching and no match clips. The status shows turned-off connections in grey. Tick them again before the event
- (Optional) Configure Scene Mapping tab to match your OBS scene names
- Set output directory in Video & Web Settings
- Click "Configure OBS Scenes" to auto-create:
   - Field scenes (Field 1, Field 2, etc.)
   - Shared FTC overlay browser source with chroma key filter
   - Overlay automatically added to all field scenes
- Fill in the fields in the Sync Settings tab to allow match upload
   - Drop me a message to get an access code
   - Match clips will be uploaded to https://jacobspctuneup.tk/FTC/MatchBox/
   - Coming soon: Full integration with <https://www.clipfarm.watch/>

### Operation
1. Start the FTC scoring system
2. Start OBS and begin streaming and recording
3. Launch MatchBox (GUI or CLI)
4. MatchBox will:
   - Connect to scoring system WebSocket
   - Switch OBS scenes based on active field
   - Start local web server for match clips
   - Process and split match videos

### Accessing Match Clips
- **Local network (mDNS)**: http://ftcvideo.local:80 (or your configured port)
- **Local network (manual)**: http://[computer-ip]:80 (or your configured port)
- **Same computer**: http://localhost:80 (or your configured port)

### Admin Page
The admin page is at `http://ftcvideo.local/admin/`. On the computer running MatchBox it opens without a password. Phones and other computers need one of:

- the **admin password**: set it on the **Remote Access** tab (type it and press **Set**, or in the web admin type it and **Save Config**). It's stored only as a salted hash, and the relay accepts it too. Untick **Accept the admin password** to turn it off without removing it;
- the **Browser Password** (same tab), meant for sharing with event staff.

There's no default password: until you set one, other devices can't log in. Changing either password logs everyone out, except the browser that made the change.

### Scoring System Events (debug page)
The admin page's **Scoring Events** tab (or **Show scoring system events** on the desktop app's Connection Settings tab) shows every message the FTC scoring system sends, with its full data, to help decide which events MatchBox should react to:

- **Display commands** (`/stream/display/command/`): what the audience display is told to show. MatchBox switches scenes and cuts clips from these.
- **Match events** (`/api/v2/stream/`): the match lifecycle (load, start, abort, commit, post). MatchBox uses `MATCH_POST` for the match overlay's results and records the rest.

The page lists each event type seen with every field that appeared in it, and the events themselves (newest first, click one for its full JSON). You can filter by stream or type, download what's shown as JSON, or clear it. Messages arrive while MatchBox is running; the ones replayed right after connecting are marked "backlog". Everything is also saved to `scoring_events_<date>.jsonl` next to the MatchBox log file.

### Bitfocus Companion
MatchBox can react to the scoring system's signals by pressing Companion buttons (Companion 3.0 or newer, using its HTTP remote control).
1. In Companion, note the HTTP port (default `8000`).
2. In MatchBox open the **Companion** tab (or the same tab in the web admin), tick **Enable Companion integration**, and enter Companion's host and port.
3. Map scoring system signals to buttons, one per line as `SIGNAL = page/row/column`:
   ```
   SHOW_PREVIEW = 1/0/0
   SHOW_MATCH = 1/0/1
   START_MATCH = 1/0/2, 1/0/3   # several buttons are fine
   MATCH_END = 1/0/4
   ```
   `SHOW_PREVIEW`, `SHOW_MATCH` and `START_MATCH` are the signals MatchBox already uses. `MATCH_END` is MatchBox's own: see [Match end](#match-end). Any other message type the scoring system sends is written to the log once (`Companion: scoring system sent 'XYZ'`), and can be mapped the same way.
4. Optionally create the custom variables `matchbox_event`, `matchbox_field` and `matchbox_match` in Companion (Variables → Custom Variables). MatchBox updates them before pressing any buttons, so button text and triggers can show e.g. `$(custom:matchbox_match)`.

Companion calls never delay scene switching or clipping: if Companion is unreachable MatchBox just logs a warning (at most every 30 seconds) and carries on. If you run `matchbox-cli.py` on the same computer as Companion, change `--web-port` (the CLI also defaults to 8000).

### Match end
The scoring system doesn't say when a match's time is up, so MatchBox sends its own `MATCH_END` when the match timer (the one the match overlay shows) runs out: **Match duration** seconds after the match start (`match_duration_seconds`, 158 by default). Map it like any scoring system message, in the Companion mappings (`MATCH_END = 1/0/4`) and the music rules (`MATCH_END = play Between matches`). It follows the timer: when MatchBox corrects the timer to the scoring system's clock, the end moves with it. An aborted match (`MATCH_ABORT`) never gets a `MATCH_END`; map `MATCH_ABORT` for that. A restarted match gets one when its new timer runs out. Each field has its own, and it sets the `matchbox_event`, `matchbox_field` and `matchbox_match` Companion variables like the other signals.

### Music
1. In the **Music** tab (desktop app or web admin), tick **Play music from MatchBox** and list the playlists, one per line: `Name = folder` (**Add folder…** fills a line in). Every audio file in the folder and its subfolders is in the playlist (MP3, M4A, FLAC, WAV, OGG).
2. Add rules for the scoring system's messages, one per line: `MESSAGE = action`, for example:
   ```
   SHOW_PREVIEW = play Walk-in
   MATCH_START = stop
   MATCH_END = play Between matches
   ```
   Actions are `play <playlist>`, `stop`, `pause`, `resume`, `next` and `volume <0-100>`. Messages from both scoring system streams work (`SHOW_PREVIEW`, `SHOW_MATCH`, `START_MATCH`, `MATCH_LOAD`, `MATCH_START`, `MATCH_ABORT`, `MATCH_COMMIT`, `MATCH_POST`...; the web admin's Scoring Events tab shows them all), and MatchBox's own `MATCH_END` (see [Match end](#match-end)). Playing the playlist that is already playing does nothing, so repeated messages never restart it.
3. Switch by hand from the Music tab: pick a playlist and **Play**, or click its button in the web admin. **Pause**, **Next track**, **Stop** and the volume slider are there too.
4. From Companion, add buttons using the **Generic HTTP Requests** module (GET or POST): `http://ftcvideo.local/music/api/play?playlist=Lunch`, `/music/api/stop`, `/pause`, `/resume`, `/toggle`, `/next`, `/volume?value=60` (or `value=+5`/`-5`) and `/status`. These are open to the local network; set a **Control PIN** to require `&pin=...`. With Companion's custom variables on, MatchBox also sets `matchbox_music` to the playlist playing (or `Stopped`).

Switching playlist, pausing and stopping fade out (**Fade**, 2 s by default), and each playlist remembers its track and position. Pick the sound card under **Audio output** (empty = the computer's default). Music is decoded by MatchBox's ffmpeg and played with `sounddevice` (on Linux, install PortAudio: `sudo apt install libportaudio2`).

### Robot Photos
1. Optionally list the event's teams in the **Photos** tab (one per line: `number name`; text pasted from a spreadsheet works). MatchBox also tries to read the team list from the scoring system, and merges the two.
2. On a phone or tablet on the event network, open `http://ftcvideo.local/photos/` (or `http://[computer-ip]/photos/`).
3. Pick the team: type the number (matching teams and their names are suggested), or tap it under **Still to photograph**. The page shows the team's name to confirm, and warns if the number isn't on the event's list.
4. Tap **Take photo**, check the preview (it says which team it will be saved as), and tap **Upload**. For a clean cut-out, move controllers, driver hubs, laptops and chairs away from the robot, and fill the frame with it (the page shows these tips too). You can photograph the next robot straight away: processing happens in the background, and the page tells you when each photo is ready.
5. Tap a photo under **Photographed teams** to see it full size, or to retake it.

**Two photos per team (red and blue alliance signs).** Robots carry red or blue signs depending on their alliance in each match. Tick **Two photos per team** in the Photos tab to photograph every robot both ways, so an overlay can show the robot the way it looks in the current match.

- The page asks which signs are on the robot, **Red signs** or **Blue signs**, and preselects the colour the team is still missing.
- The page also shows which way the robot should face: **red-sign photos with the robot's front pointing right, blue-sign photos pointing left**. This shows as a big arrow before you shoot, an arrow on the preview to check against, and a reminder when switching colours. The red and blue alliances then face each other in an overlay. The convention is the `FACING` constant at the top of the script in `web_photos/index.html`.
- After uploading one colour it keeps the team selected and switches to the other: swap the signs, turn the robot around, and take the second photo.
- A team counts as done once it has both. The gallery shows each team's red and blue photos side by side, and tapping a missing one starts that photo.

MatchBox removes the background, drops stray objects that aren't part of the robot (like a loose ball on the floor), and fits the robot onto a fixed-size transparent canvas (1200 × 900 by default).

**Match lineup overlay.** MatchBox includes a full-screen overlay for an OBS Browser Source (1920×1080) at `http://ftcvideo.local/overlays/match.html` (the Robot Photos tab shows the exact link). It shows the next match's red and blue teams, with their numbers, names and robot photos. Red teams get their red-sign photo, blue teams their blue-sign photo, or the team's single photo if that's all there is. Red robots face right and blue robots face left, so they face each other across the middle. It changes by itself, with a slide-in animation, whenever the scorekeeper shows a match preview on the audience display (`SHOW_PREVIEW`), while MatchBox is running.

During the match it clears away so the field camera underneath shows through, and the teams line up along the bottom: red robots bottom-left, blue robots bottom-right, and in the middle the match timer with the current period. It appears when the scorekeeper shows the match (`SHOW_MATCH`). The timer starts at the match start (`MATCH_START`) and counts down 0:30 **Autonomous**, 0:08 **Transition**, then 2:00 **TeleOp**, whose last minute is **Flowers**. `MATCH_ABORT` stops it. Put the browser source above your camera source in OBS. The timer runs on MatchBox's clock, so it stays right even if OBS is on another computer.

**Full-screen version** (no camera): `http://ftcvideo.local/overlays/match.html?fullscreen=1`. The lineup and results are the same, but during the match the background stays and the match fills the screen: red robots down the left, blue robots down the right, and a large timer with the period in the middle.

When the match's results are posted (`MATCH_POST`), it switches to the result: "Red Alliance Wins" or "Blue Alliance Wins", both scores with the winner's larger, the winning alliance's robots, and the background turns the winner's colour. A tie shows both alliances on the red/blue background. The results don't name the teams, so they come from that match's preview: if MatchBox wasn't running when the match was previewed, only the score is shown. The next preview switches back to the lineup. Options, added to the URL:

- `?field=1`: only follow matches on field 1 (use one source per field)
- `event=Event Name`: a line under the title; `title=...` changes the title; `match=0` hides the match name
- `logo=<image url>`: a corner logo; `watermark=<image url>`: a faint image in the middle
- `transparent=1`: no background
- `results=0`: never switch to the result screen; `timer=0`: never switch to the match screen
- `fullscreen=1`: the full-screen version (see above); `matchBackground=1`: keep the background behind the bottom bar
- `auto=30&transition=8&teleop=120&endgameAt=60`: the periods' lengths in seconds, and when, in TeleOp's countdown, the last part starts. `autoLabel`, `transitionLabel`, `teleopLabel`, `endgameLabel` (default `Flowers`), `readyLabel`, `overLabel` and `abortedLabel` rename them, e.g. for next season's game
- `redTeam1=10298&redName1=...&blueTeam1=...` (up to 3 per alliance): a fixed lineup instead of following the scoring system. Add `redScore=62&blueScore=68` to show it as a result, or `elapsed=95&freeze=1` to show the match screen 95 seconds in, e.g. to try the look

**BioBuzz overlay.** `http://ftcvideo.local/overlays/biobuzz.html` is the same overlay in this season's black-and-honey look, with the score details from the scoring system, like the audience display's:

- **Lineup**: both alliances with their robot photos, team numbers, names and rankings.
- **During the match**: a scoreboard along the bottom (the camera shows through above it): each alliance's robots with their **L**eave and **P**ark (autonomous park until TeleOp, then the end park), hive tips, flowers owned out of 4, foul points the other alliance gave them (when there are some), the score, and the timer in the middle. `?fullscreen=1` is the no-camera version: robots down each side, a large timer, and the scores and details in the middle.
- **Results**: "Red/Blue Alliance Wins" with both alliances' robots (the winner's under a Winner header), both scores, and the breakdown: Leave & Park, Hive, Flower, Garden and Foul points for each alliance. Qualification matches also show the ranking points each alliance earned (Swarm, Pollinator 1, Pollinator 2), and a new event high score is marked.

The details come from the scoring system's `SCORE_UPDATE` messages during the match and `SHOW_RESULTS` when the results are shown, so they're as current as the scorekeeper's (referee tablets') scoring. It takes the same options as `match.html` (`field`, `title`, `event`, `match`, `results`, `timer`, `fullscreen`, `matchBackground`, `transparent`, `logo`, the period lengths and labels), plus `details=0` to hide the details during the match and `rp=0` to hide ranking points. `demo=lineup`, `demo=auto`, `demo=teleop`, `demo=endgame`, `demo=results` or `demo=tie` shows sample teams and scores, to try the look without the scoring system. To show the season logo in the title panels, save it in the `web_overlays` folder and add e.g. `logo=biobuzz-logo.svg`.

**Using the photos (e.g. in an overlay):** every photo is named after its team number.

- Files: `<output dir>/<event code>/robot_photos/processed/<team>.png`, or `<team>-red.png` and `<team>-blue.png` with two photos per team. Thumbnails are in `thumbs/`, and every original upload is kept in `originals/`.
- URL: `http://ftcvideo.local/photos/img/processed/<team>.png`, or `<team>-red.png` / `<team>-blue.png`, usable as an OBS Browser or Image source. An overlay can build the name from a team's number and alliance.
- List: `http://ftcvideo.local/photos/api/photos` is a JSON list of all photos, with team number, sign colour, name and URL.
- A retake replaces the team's file, so an overlay pointing at a team always shows the latest photo.
- Photos are not uploaded by Sync.

**How the background is removed.** A background removal model cuts out everything that stands out in the photo, which at an event is often more than the robot. MatchBox then cleans that up:

1. **People are removed**: team members behind the robot, hands on it, an arm holding a phone. A person detector finds them and a person segmentation model outlines them.
2. **Only the robot is kept**: anything not touching it is dropped (controllers and driver hubs on the table, table legs, cables).
3. **A closer second look**: the model runs again on a crop around the robot, for sharper detail (wires, perforated plates). It can only refine what the first pass kept, so nothing that was removed comes back.

Things touching the robot (a controller against a wheel, a chair right behind it) can't be told apart from it, so clear them away before taking the photo.

**Background removal models** (Photos tab), chosen by comparing methods on real event photos (see `experiments/background_removal/`):

- **BiRefNet 512 px** (default): the best cut-outs, with clean open frames and solid robots. It is a 941 MB one-time download, uses about 3.3 GB of RAM while processing, and takes ~14 s per photo on 2 CPU threads (two passes). The models are released after 10 idle minutes.
- **U²-Net**: a 176 MB download, about 1 GB of RAM, and a couple of seconds per photo, but it tends to fill in open robot frames with floor. Use it on low-memory computers.
- Removing people uses two more models with either choice: YOLOX-S (36 MB) and U²-Net human segmentation (176 MB).

Notes:

- **Download the models before the event.** They are downloaded the first time they're needed and stored in `~/.u2net` (set `U2NET_HOME` to change this). Use **Download model now** in the Photos tab while you have good internet. Without the model, or without the `onnxruntime` package, photos are still saved and resized, just without the cut-out. They're marked "no cut-out" so you can **Reprocess all photos** later. Without the two people models, cut-outs still happen but people stay in; the Photos tab says so.
- Anyone on the network can open the page. Set an **Upload PIN** in the Photos tab to require one for uploads.
- Processing uses at most two CPU threads and handles one photo at a time, so it won't starve OBS on the same computer.
- Photo capture is meant for the local network. Uploads can't go through the Remote Access relay, which limits request sizes to about 1 MB.
- The scoring-system team list uses the scoring system's local API (`/api/v1/events/<code>/teams/`), which is only documented inside the scoring software. If it isn't available, the Photos tab says why, and the list from settings is used.

## Troubleshooting

### OBS Connection Issues
- Check OBS WebSocket server is enabled (Tools > WebSocket Server Settings)
- Verify password matches
- Ensure OBS is running before starting MatchBox
- To start without OBS (for testing), untick **Connect to OBS** on the Connection Settings tab
- Check Windows firewall isn't blocking connections

### Admin Page Issues
- Other devices can't log in: set an admin password or a Browser Password on the Remote Access tab (the login page says when neither is set)

### FTC Scoring System Issues
- Verify event code is correct
- Check scoring system is running and accessible
- Test WebSocket URL in browser: `ws://<scoring system host>/stream/display/command/?code=YOUREVENTCODE`

### Web Interface Issues
- Check if port is already in use
- Try different port number
- Verify output directory permissions
- Check firewall settings for HTTP access

### Companion Buttons Not Pressing
- Check the Companion host/port, and that the Companion HTTP API is reachable from this computer
- Button locations are `page/row/column` as in Companion's HTTP API (page starts at 1, row and column at 0)
- Watch the log: every action is logged (`Companion: START_MATCH -> pressed button 1/0/2`), as are failures
- `custom variable ... doesn't exist` means the variable has to be created in Companion first

### Robot Photos
- No cut-out / "no cut-out" badge: see the Photos tab for why (usually the model has not been downloaded yet), then **Reprocess all photos**
- No team list on the photo page: check the scoring system host and event code, or list the teams in the Photos tab. The tab shows where the list came from, or why the scoring system's list couldn't be read
- Two robots in one photo: background removal keeps both. Retake with only the team's robot in frame
- A controller, driver hub or chair is still in the cut-out: it was touching the robot (or right behind it). Move it away and retake
- People are still in the cut-outs: the Photos tab says whether the people-removal models are downloaded, or why they can't be used
- Processing is slow or the computer runs out of memory: switch the model to U²-Net in the Photos tab
- Can't open the page from a phone: use the computer's IP address instead of `ftcvideo.local` (some phones don't resolve `.local` names)

### Scene Switching Not Working
- Verify field-to-scene mapping matches OBS scene names
- Check OBS scenes exist
- Monitor log for WebSocket messages
- Test manual scene switching in OBS

## Developer Information

### Software Dependencies
- Python 3.12+
- `ffmpeg` and `ffprobe` for video encoding
- `rsync` for rsync-based remote clip uploading
- OBS Studio with WebSocket server enabled
- Official *FIRST* Tech Challenge Live Scoring System accessible on the network

### Python setup
```bash
python3 -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
```

For building binaries with pyinstaller:

```bash
pip install -r pyinstaller-build-reqs.txt
pyinstaller matchbox.spec
```
