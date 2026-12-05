#!/usr/bin/env python3
"""Write a blank ecodesign JSON to fill in from your EN 14825 / EU 811/2013 data sheet, or check a filled-in one.

  python3 tools/ecodesign_template.py new  > ecodesign.json     # blank template
  python3 tools/ecodesign_template.py check ecodesign.json      # validate + print curve summary
"""
import json
import pathlib
import sys

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1] / "custom_components" / "heat_pump_foresight"))
import design_curve as dc  # noqa: E402

TEMPLATE = {
    "unit": "Make Model kW",
    "source": "EU 811/2013 data sheet, Heating - Average climate",
    "points": {
        "W35": {t: {"pdh_kw": 0.0, "cop": 0.0} for t in ("-10", "-7", "2", "7", "12")},
        "W55": {t: {"pdh_kw": 0.0, "cop": 0.0} for t in ("-10", "-7", "2", "7", "12")},
    },
}

if __name__ == "__main__":
    if len(sys.argv) >= 2 and sys.argv[1] == "new":
        print(json.dumps(TEMPLATE, indent=1))
    elif len(sys.argv) == 3 and sys.argv[1] == "check":
        try:
            c = dc.load_file(sys.argv[2])
        except (dc.DesignDataError, OSError) as ex:
            sys.exit(f"INVALID: {ex}")
        print(f"OK: {c.name}  max {c.max_kw:.1f} kW  part-load from {c.part_load_temp:g} C"
              + ("  (W55 estimated from W35)" if c.estimated_w55 else ""))
        for to in (-7, 2, 7, 12):
            print(f"  {to:>3} C  COP W35 {dc.design_cop(to, 35):.2f}  W55 {dc.design_cop(to, 55):.2f}"
                  f"  min output {dc.min_output_kw(to):.2f} kW")
    else:
        sys.exit(__doc__)
