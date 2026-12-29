# Nexus Optimizer 4.1.0

## File safety and controls

- Select files before compressing to run just those rows. The main button shows the count and Ctrl+Enter runs the same action. A separate button runs all eligible files. Selecting only completed files never starts the rest of the list.
- A preview shows the first planned result and the original file's destination. Picking a separate output folder keeps inputs in place. Completed rows compare the saved files without another compression pass. Drag either picture in detail view to pan both.
- Changing languages retains selection, order, status and the paths used for comparison. Removing or clearing active rows is blocked.
- Stop no longer waits for encoders on the UI thread. Results already published are accounted for. Resume selects the interrupted and pending part of the batch.
- Closing with unsaved scans offers export, return or explicit discard. An incomplete export keeps the window open. Suspected blanks and interrupted scans can be reviewed before exit.

## Performance and quality

- Large lists use indexed row lookups, grouped updates and on-demand photo thumbnails. Folder discovery, image header checks and multi-page TIFF import run in the background. Mixed folders can be split between tabs.
- Clearing or removing multiple scan pages updates the recovery journal in one atomic write. Individual page arrivals remain recoverable.
- PDF validation uses native pixel statistics and checks partially covered edges. Layered scans release large intermediate buffers earlier and compare decoded JPEG layers against the source. RGB photo analysis skips two full-image conversions.
- Video rows report the actual encoder and fallback. The speed selector reflects the encoder's capabilities.
