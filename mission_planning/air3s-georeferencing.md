# Air 3S: Direct Georeferencing and Waypoint Mapping

Placing Air 3S photos (and Mask R-CNN detections in them) on the map from the photo tags alone, and flying waypoint routes with planned image overlap. Camera specs: `calc_drone_gsd.py` (`DJI_Air_3S`).

## 1. What each photo records

From the EXIF/XMP of our Air 3S photos (`exiftool -a -G1 -s <photo>`):

| Tag | Example | Use |
|---|---|---|
| `GPSLatitude`, `GPSLongitude` (WGS 84) | 32°51'14.66" N, 117°15'37.55" W | Camera position |
| `XMP-drone-dji:RelativeAltitude` | +48.9 | Height above the takeoff point (barometric) |
| `XMP-drone-dji:AbsoluteAltitude` | +2.7 | **Unreliable; don't use** (2.7 m while 48.9 m above takeoff) |
| `XMP-drone-dji:GimbalPitchDegree` | −89.9 | −90 = camera straight down |
| `XMP-drone-dji:GimbalYawDegree` | 17.9 | Camera heading (degrees from north) |
| `XMP-drone-dji:GimbalRollDegree` | 0.0 | Camera roll |
| `FocalLength`, image size, `Model` | 8.7 mm, 8192 × 6144, FC9113 | Camera geometry (FC9113 = wide, FC9184 = tele) |

Flight roll/pitch/yaw are also recorded; the gimbal angles are the ones that matter for the camera.

## 2. Direct georeferencing

For a nadir photo (pitch ≈ −90°):

1. **Height above the surface:** `RelativeAltitude`, corrected for the takeoff point's height above the surface being imaged. From a beach at sea level, it's the height above the water.
2. **Footprint size:** width = H × sensor_width / focal_length; height = H × sensor_height / focal_length. Air 3S wide at 48.9 m: about 70.5 m × 52.8 m (GSD about 0.86 cm).
3. **Pixel → ground offset:** for pixel (col, row), offset from the image center = ((col − W/2) × GSD, (H/2 − row) × GSD) in camera axes.
4. **Rotate by the heading:** rotate the offset by `GimbalYawDegree` (camera up direction = heading) into east/north.
5. **Add to the camera position** in a projected CRS (UTM zone 11N, EPSG:32611, for San Diego), then back to lat/lon if needed.

Applied to the four corners, this gives each photo's footprint polygon; applied to a detection's center pixel, it gives the animal's location. If the gimbal isn't straight down, the footprint becomes a trapezoid (needs the full camera rotation, not just the heading).

**When to use it:** over water, where WebODM can't mosaic (waves give no fixed features to match), and for mapping detections without building a mosaic. Over land with overlapping photos, WebODM is far more accurate.

**Expected error (estimates):** GPS about 1–2 m; heading about ±2° (about 1.2 m at the edge of a 70 m footprint); a 1 m height error scales the footprint by about 2%. A few meters overall: fine for counts and positions, not for cm-level mapping.

**Lens distortion:** points near image edges are off by more. WebODM's camera calibration from a land flight (`cameras.json`: focal, k1–k3, p1–p2) can be used to undistort pixel coordinates first.

## 3. Waypoint mapping with the Air 3S

The Air 3S has no DJI mapping mode (that's Pilot 2 on the Mavic 3M), but DJI Fly's waypoint flights can fly a lawnmower pattern.

**Planning numbers** (wide camera, long image side across the flight line):

- Across-track footprint = H × 12.5 / 8.67; along-track footprint = H × 9.37 / 8.67.
- Line spacing = across-track footprint × (1 − side overlap).
- Photo spacing = along-track footprint × (1 − front overlap).
- Speed = photo spacing / photo interval.

Example at 50 m, 70% side and 80% front overlap: footprint 72 m × 54 m; lines 21.6 m apart; a photo every 10.8 m; at a 2 s interval, 5.4 m/s.

**Route:** waypoints at the two ends of each line, at constant height, gimbal at −90°, camera heading fixed for the whole flight, timed interval photos between the ends. A Python planner could compute the waypoints from a polygon (as for the Mavic 3M) and write a GeoPackage to check in QGIS.

**To check in DJI Fly before relying on this:**
- Whether a waypoint route can start interval (timed) shooting, and the shortest interval at 50 MP vs 12 MP.
- Whether routes can be imported (e.g., KMZ) or must be placed by hand; whether saved routes can be reflown exactly.
- Whether heights are relative to takeoff (likely), which matters on sloping ground.
- Third-party apps (e.g., Litchi) and their Air 3S support.

## Sources

- Camera specs: https://www.dji.com/air-3s/specs and EXIF of our photos (see `calc_drone_gsd.py`).
- Photo tags: our Air 3S photos, `Missions-Training/LaJollaShores-11nov2025/`.
- Error estimates and DJI Fly waypoint behavior are from general knowledge, not yet tested.
