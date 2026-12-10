#!/usr/bin/env python3
"""
MatchBox CLI - Command line interface for MatchBox
"""

import argparse
import sys
import json
import asyncio
import signal
from typing import cast
from matchbox import MatchBoxConfig, MatchBoxCore

def main():
    """Main CLI function"""
    parser = argparse.ArgumentParser(
        description="MatchBox™ for FIRST® Tech Challenge - CLI",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog="""
Examples:
  %(prog)s --event-code MYEVENT123 --obs-password mypass
  %(prog)s --config matchbox_config.json
  %(prog)s --event-code TEST --configure-obs-only
        """
    )

    # Configuration
    _ = parser.add_argument("--config", "-c", help="Load configuration from JSON file")
    _ = parser.add_argument("--save-config", help="Save current configuration to JSON file")

    # FTC Settings
    ftc_group = parser.add_argument_group("FTC Scoring System")
    _ = ftc_group.add_argument("--event-code", required=True, help="FTC Event Code (required)")
    _ = ftc_group.add_argument("--scoring-host", default="localhost", help="Scoring system host (default: localhost)")
    _ = ftc_group.add_argument("--scoring-port", type=int, default=80, help="Scoring system port (default: 80)")
    _ = ftc_group.add_argument("--scoring-username", default="", help="Scoring system login, for blanking the field screens after each match")
    _ = ftc_group.add_argument("--scoring-password", default="", help="Scoring system password (or set scoring_password in the config file)")
    _ = ftc_group.add_argument("--blank-after-match", action="store_true", help="Blank the field screens when each match ends (needs the scoring system login)")
    _ = ftc_group.add_argument("--no-scoring", action="store_true", help="Run without the scoring system (no match events), e.g. to test other features")

    # OBS Settings
    obs_group = parser.add_argument_group("OBS Settings")
    _ = obs_group.add_argument("--obs-host", default="localhost", help="OBS WebSocket host (default: localhost)")
    _ = obs_group.add_argument("--obs-port", type=int, default=4455, help="OBS WebSocket port (default: 4455)")
    _ = obs_group.add_argument("--obs-password", default="", help="OBS WebSocket password")
    _ = obs_group.add_argument("--no-obs", action="store_true", help="Run without OBS (no scene switching or clips), e.g. to test other features")

    # Scene Mapping
    scene_group = parser.add_argument_group("Scene Mapping")
    _ = scene_group.add_argument("--field1-scene", default="Field 1", help="Scene name for Field 1 (default: 'Field 1')")
    _ = scene_group.add_argument("--field2-scene", default="Field 2", help="Scene name for Field 2 (default: 'Field 2')")
    _ = scene_group.add_argument("--field3-scene", default="Field 3", help="Scene name for Field 3 (default: 'Field 3')")

    # Video and Web Settings
    video_group = parser.add_argument_group("Video & Web Settings")
    _ = video_group.add_argument("--output-dir", default="./match_clips", help="Output directory for match clips (default: ./match_clips)")
    _ = video_group.add_argument("--web-port", type=int, default=8000, help="Local web server port (default: 8000)")

    # Actions
    action_group = parser.add_argument_group("Actions")
    _ = action_group.add_argument("--configure-obs-only", action="store_true", help="Only configure OBS scenes and exit")
    _ = action_group.add_argument("--test-connection", action="store_true", help="Test connections to OBS and FTC scoring system")

    # Other
    _ = parser.add_argument("--verbose", "-v", action="store_true", help="Enable verbose logging")

    args = parser.parse_args()

    # Load configuration
    config: MatchBoxConfig = MatchBoxConfig()
    if cast(str, args.config):
        try:
            with open(cast(str, args.config), 'r') as f:
                file = json.load(f)  # pyright: ignore[reportAny]
                config.__dict__.update(file)  # pyright: ignore[reportAny]
                # Fix field_scene_mapping keys to be integers (JSON deserializes them as strings)
                if 'field_scene_mapping' in file:
                    config.field_scene_mapping = {int(k): v for k, v in file['field_scene_mapping'].items()}  # pyright: ignore[reportAny]
            print("Configuration loaded from" + cast(str, args.config))
        except Exception as e:
            print(f"Error loading config file: {e}")
            sys.exit(1)
    else:
        try:
            with open("matchbox_config.json", "r") as f:
                file = json.load(f)  # pyright: ignore[reportAny]
                config.__dict__.update(file)  # pyright: ignore[reportAny]
                # Fix field_scene_mapping keys to be integers (JSON deserializes them as strings)
                if 'field_scene_mapping' in file:
                    config.field_scene_mapping = {int(k): v for k, v in file['field_scene_mapping'].items()}  # pyright: ignore[reportAny]
            print("Configuration loaded from matchbox_config.json")
        except FileNotFoundError:
            print("No configuration file found")
        except Exception as e:
            print(f"Error loading configuration: {e}")
    
    # Update config from arguments
    if cast(str, args.event_code): config.event_code = cast(str, args.event_code)
    if cast(str, args.scoring_host): config.scoring_host = cast(str, args.scoring_host)
    if cast(int, args.scoring_port): config.scoring_port = cast(int, args.scoring_port)
    if cast(str, args.obs_host): config.obs_host = cast(str, args.obs_host)
    if cast(int, args.obs_port): config.obs_port = cast(int, args.obs_port)
    if cast(str, args.obs_password): config.obs_password = cast(str, args.obs_password)
    if cast(str, args.output_dir): config.output_dir = cast(str, args.output_dir)
    if cast(int, args.web_port): config.web_port = cast(int, args.web_port)
    if cast(bool, args.no_scoring): config.scoring_enabled = False
    if cast(str, args.scoring_username): config.scoring_username = cast(str, args.scoring_username)
    if cast(str, args.scoring_password): config.scoring_password = cast(str, args.scoring_password)
    if cast(bool, args.blank_after_match): config.blank_enabled = True
    if cast(bool, args.no_obs): config.obs_enabled = False
    if cast(str, args.field1_scene): config.field_scene_mapping = {
        1: cast(str, args.field1_scene),
        2: cast(str, args.field2_scene),
        3: cast(str, args.field3_scene)
    }

    # Save config if requested
    if cast(str | None, args.save_config):
        try:
            with open(cast(str, args.save_config), 'w') as f:
                json.dump(config, f, indent=2)
            print(f"Configuration saved to {cast(str, args.save_config)}")
            return
        except Exception as e:
            print(f"Error saving config file: {e}")
            sys.exit(1)

    # Create MatchBox instance
    matchbox = MatchBoxCore(config)

    # Set up logging
    if cast(bool, args.verbose):
        import logging
        logging.getLogger().setLevel(logging.DEBUG)

    if cast(bool, args.configure_obs_only):
        print("Configuring OBS scenes...")
        if matchbox.configure_obs_scenes():
            print("✅ OBS scenes configured successfully!")
        else:
            print("❌ Failed to configure OBS scenes")
            sys.exit(1)
        return

    if cast(bool, args.test_connection):
        print("Testing connections...")

        # Test OBS connection
        print("Testing OBS connection...")
        if matchbox.connect_to_obs():
            print("✅ OBS connection successful")
            matchbox.disconnect_from_obs()
        else:
            print("❌ OBS connection failed")

        # Test FTC connection (basic websocket test)
        print("Testing FTC scoring system connection...")
        ftc_ws_url = f"ws://{config.scoring_host}:{config.scoring_port}/stream/display/command/?code={config.event_code}"
        print(f"Trying to connect to: {ftc_ws_url}")

        try:
            import websockets.client
            async def test_ftc():
                try:
                    async with websockets.client.connect(ftc_ws_url, open_timeout=5) as _:
                        print("✅ FTC scoring system connection successful")
                        return True
                except Exception as e:
                    print(f"❌ FTC scoring system connection failed: {e}")
                    return False

            success = asyncio.run(test_ftc())
            if not success:
                sys.exit(1)
        except Exception as e:
            print(f"❌ Error testing FTC connection: {e}")
            sys.exit(1)

        if config.scoring_username:
            print("Testing the scoring system login...")
            ok, message = matchbox.scoring_control.check_login()
            print("✅ Scoring system login successful" if ok else f"❌ Scoring system login failed: {message}")
            if not ok:
                sys.exit(1)

        print("✅ All connections successful!")
        return

    # Normal operation
    print("Starting MatchBox™ for FIRST® Tech Challenge...")
    print(f"Event Code: {config.event_code}")
    print(f"Scoring System: {config.scoring_host}:{config.scoring_port}" if config.scoring_enabled else "Scoring System: not connecting (turned off)")
    print(f"OBS WebSocket: {config.obs_host}:{config.obs_port}" if config.obs_enabled else "OBS WebSocket: not connecting (turned off)")
    if config.blank_enabled:
        print(f"Field screens: blanked {config.blank_delay_seconds:g} s after each match ({config.blank_commands})")
    print(f"Match clips will be available at: http://localhost:{config.web_port}")
    print()
    print("Press Ctrl+C to stop")

    # Set up signal handler for graceful shutdown
    def signal_handler(_sig: int, _frame: object) -> None:
        print("\n🛑 Shutting down MatchBox...")
        sys.exit(0)

    _ = signal.signal(signal.SIGINT, signal_handler)
    _ = signal.signal(signal.SIGTERM, signal_handler)

    try:
        asyncio.run(matchbox.monitor_ftc_websocket())
    except KeyboardInterrupt:
        print("\n🛑 Shutting down MatchBox...")
    except Exception as e:
        print(f"❌ Error: {e}")
        sys.exit(1)

if __name__ == "__main__":
    main()