// Quick upload of /app/frontend/build to Pinata
import fs from "fs";
import path from "path";
import FormData from "form-data";

const JWT = process.env.PINATA_JWT;
const BUILD_DIR = "/app/frontend/build";

if (!JWT) { console.error("Missing PINATA_JWT"); process.exit(1); }

const files = [];
function walk(dir, base = "") {
  for (const e of fs.readdirSync(dir, { withFileTypes: true })) {
    const full = path.join(dir, e.name);
    const rel = path.posix.join(base, e.name);
    if (e.isDirectory()) walk(full, rel);
    else files.push({ full, rel });
  }
}
walk(BUILD_DIR);
console.log(`Found ${files.length} files`);

const form = new FormData();
for (const f of files) {
  form.append("file", fs.createReadStream(f.full), { filepath: `site/${f.rel}` });
}
form.append("pinataOptions", JSON.stringify({ cidVersion: 1, wrapWithDirectory: false }));
form.append("pinataMetadata", JSON.stringify({ name: `ipfs-menu-${Date.now()}` }));

const res = await fetch("https://api.pinata.cloud/pinning/pinFileToIPFS", {
  method: "POST",
  headers: { Authorization: `Bearer ${JWT}`, ...form.getHeaders() },
  body: form,
});

if (!res.ok) {
  console.error("Pinata error", res.status, await res.text());
  process.exit(1);
}
const data = await res.json();
console.log("\n✅ CID:", data.IpfsHash);
console.log("   Size:", (data.PinSize / 1024 / 1024).toFixed(2), "MB");
console.log("   Pinata preview: https://gateway.pinata.cloud/ipfs/" + data.IpfsHash);
console.log("   Dweb subdomain: https://" + data.IpfsHash + ".ipfs.dweb.link");
console.log("   ENS contenthash to paste: ipfs://" + data.IpfsHash);
