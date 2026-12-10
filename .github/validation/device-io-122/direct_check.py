"""Read or write only the positively identified device for this run."""

import os
from pathlib import Path
import re
import sys

from qualify import direct, invoke, require


def main():
    name, identity, mode, sectors = sys.argv[1:]
    require(os.geteuid() == 0 and re.fullmatch(r"tach122-\d{4,16}-[0-9a-f]{16}", name), "invalid direct target")
    require(mode in {"linear","error"} and sectors in {"131072","4194304"}, "invalid direct mode")
    node = Path("/dev/mapper") / name
    dev = node.resolve(strict=True)
    sysblock = Path("/sys/class/block") / dev.name
    require(re.fullmatch(r"dm-\d+", dev.name) and (sysblock / "dev").read_text().strip() == identity and
            (sysblock / "dm/uuid").read_text().strip() == "TACHYRON-122-" + name.removeprefix("tach122-"), "foreign direct target")
    table = invoke("read direct target table", "dmsetup", "table", name).split()
    require(table[:3] == ["0",sectors,mode], "direct target changed")
    import json
    print(json.dumps(direct(node, expect_eio=mode=="error")))


if __name__ == "__main__":
    main()
