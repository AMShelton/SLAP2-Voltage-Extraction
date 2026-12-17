"""``python -m slap2_voltage_extraction`` still runs the VOLTex command line."""

from voltex.__main__ import main

if __name__ == "__main__":
    raise SystemExit(main())
