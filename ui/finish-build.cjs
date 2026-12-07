// The two steps after "vite build" (docs/decisions/0001-board-pages-in-react.md).
const fs = require("fs");
const path = require("path");
const zlib = require("zlib");
const { sort } = require("@compiled/css");

const dist = path.join(__dirname, "../gemba/pages/dist");
const assets = path.join(dist, "assets");
const LIMIT_KB = 350;

// 1. The Atlassian packages ship their styles as many small rules. The page layout is wrong until these rules are sorted.
for (const name of fs.readdirSync(assets).filter((name) => name.endsWith(".css"))) {
  const file = path.join(assets, name);
  fs.writeFileSync(file, sort(fs.readFileSync(file, "utf8"), { sortAtRulesEnabled: true, sortShorthandEnabled: true }));
}

// 2. The stopping rule: the compressed page script stays at or below the limit. The page script is the one that
// index.html names. A page also loads some small theme files, which this check does not count.
const script = fs.readFileSync(path.join(dist, "index.html"), "utf8").match(/src="\/ui\/assets\/([^"]+\.js)"/)[1];
const kB = zlib.gzipSync(fs.readFileSync(path.join(assets, script))).length / 1000;
console.log(`page script: ${kB.toFixed(0)} kB compressed (limit ${LIMIT_KB} kB)`);
if (kB > LIMIT_KB) {
  console.error("The page script is above the limit of decision record 0001. Remove code, or change the record first.");
  process.exit(1);
}
