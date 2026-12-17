# Nexus Optimizer 4.0.3

## Colour scans are no longer damaged by the compact layers

- A scan with a photograph or colour on it (a passport or ID page, a certificate with a coloured frame, a page with a logo or a pasted photo) could come out with the photo turned into flat dark patches and the colours faded: the check that every layered page looks at least as good as an ordinary JPEG compared whole pages in shades of grey, and a photo on a few per cent of the page hardly moved the result. The check now also compares every ~5 mm square of the page in colour; where anything would look worse, the page stays an ordinary JPEG.
- Colour inside the layers stays true: the paper layer under the letters takes the colour around them (highlighter bands and coloured fields keep their colour, no white halo around the text), and coloured ink and coloured backgrounds are stored without averaging colour over neighbouring pixels (a red seal next to blue text no longer turns purple).
- Plain documents on white paper are as small as before (about 40–90 KB per page).
