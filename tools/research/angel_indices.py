"""List Angel's NSE / BSE index tokens from the public scrip master (3 Dec 2026: Markets live sector ranking needs them). Prints R| lines."""
import requests

D = requests.get("https://margincalculator.angelbroking.com/OpenAPI_File/files/OpenAPIScripMaster.json", timeout=120).json()
for x in D:
    if x.get("instrumenttype") == "AMXIDX" and x.get("exch_seg") in ("NSE", "BSE"):
        print("R|", x["exch_seg"], x["token"], "|", x.get("symbol"), "|", x.get("name"), flush=True)
