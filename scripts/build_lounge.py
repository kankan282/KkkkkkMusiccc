"""Build the local SANA X MUSIC listening-room cover; no runtime network fetch."""
try:
    from scripts.build_panels import build_lounge
except ModuleNotFoundError:
    from build_panels import build_lounge

if __name__ == '__main__':
    print(build_lounge())
