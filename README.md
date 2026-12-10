# QuadPCB plugin for KiCad

See your board's QuadPCB price and order PCBs or assembly from KiCad's PCB editor in one click.

The **Order from QuadPCB** button:

- shows the price for the quantity you pick, with or without assembly
- exports the Gerber and drill files, and the BOM and pick-and-place files for assembly, from a temporary copy of the board (your board file is not changed)
- uploads them to QuadPCB and opens the quote in your browser with the board size, layer count, quantity and assembly details filled in
- or saves the zip only, in a `quadpcb` folder next to your board

Works with KiCad 9 and 10.

## Install

From KiCad's **Plugin and Content Manager**, or download the zip from https://quadpcb.com/design-tools and use **Install from File**.

## What is sent to QuadPCB

The price check sends only the board size, layer count, quantity and part counts. The order files are uploaded only when you click **Get instant quote**. Files that are not used in an order are deleted after 7 days.

## Build

    python build.py

writes the package zip and the entry for KiCad's add-on repository (`pcm-submission/`).

## Issues

Report problems here, or at https://quadpcb.com/help#contact.

## License

MIT, see LICENSE.
