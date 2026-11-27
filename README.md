# PhoneLink

Phone = touchpad + scroll wheel + gyro steering wheel (virtual Xbox controller) for BeamNG.drive.

## Run on PC
1. `pip install -r requirements.txt` then `python server.py`
   (or push this folder to GitHub: Actions builds `PhoneLink.exe` under Artifacts)
2. Scan the QR / open the URL in iPhone Safari (same Wi-Fi). Accept the certificate warning
   (Show Details > visit this website). The PIN in the URL stops others on your network from connecting.
3. Optional: Share > Add to Home Screen for a full-screen app icon.

## BeamNG
- Gyro Wheel tab, hold phone like a wheel (screen facing you), tap Calibrate, tweak Range.
- BeamNG > Options > Controls: pick the "Xbox 360 Controller". Steering = left stick, gas/brake = triggers.
- Allow port 8443 in Windows Firewall when prompted.

## New in v2
- UI is always landscape (rotates itself even with iOS rotation lock on).
- **PC Screen** tab: live view of your main monitor. Touch to move the cursor, tap = click, hold = drag,
  two-finger drag = scroll, two-finger tap = right click. Keyboard button + Esc/Tab/Alt+Tab/Win/arrows bar.
- **Haptics**: ticks on buttons, scroll ratchet, steering detents, double tap at full lock, and the game's rumble
  is forwarded to the phone. iOS Safari has no vibration API, so this uses the Taptic "switch" trick (iOS 17.4+,
  one tick style). Android Chrome uses real vibration.
- Dependencies added: mss, pillow.
