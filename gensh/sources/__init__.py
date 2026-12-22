from . import ddr, akwam, laroza, myseed

SOURCES = {"ddr": ddr, "akwam": akwam, "laroza": laroza, "myseed": myseed}


def get(name):
    return SOURCES[name]
