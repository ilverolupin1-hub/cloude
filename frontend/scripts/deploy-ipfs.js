#!/usr/bin/env node
/**
 * Build the React app and upload the build folder to Pinata IPFS.
 * Returns a CIDv1 ready to be set as ENS contenthash.
 *
 * Usage:
 *   REACT_APP_BACKEND_URL="https://your-backend.com" PINATA_JWT="..." node scripts/deploy-ipfs.js
 *
 * The script will:
 *   1. yarn build (with the provided REACT_APP_BACKEND_URL)
 *   2. Upload the build/ directory recursively to Pinata
 *   3. Print the CIDv1 (e.g. bafy...) and the ENS contenthash you must paste
 *      into app.ens.domains > Records > Content
 */
const fs = require("fs");
const path = require("path");
const { execSync } = require("child_process");

const ROOT = path.join(__dirname, "..");
const BUILD_DIR = path.join(ROOT, "build");

function fail(msg) {
    console.error("\\n❌ " + msg + "\\n");
    process.exit(1);
}

async function main() {
    const jwt = process.env.PINATA_JWT;
    const backendUrl = process.env.REACT_APP_BACKEND_URL;

    if (!jwt) fail("PINATA_JWT env var is required. Get it from app.pinata.cloud > API Keys.");
    if (!backendUrl) fail("REACT_APP_BACKEND_URL env var is required (public URL of your FastAPI backend).");

    console.log("🛠️  Building React app with backend:", backendUrl);
    execSync(`REACT_APP_BACKEND_URL="${backendUrl}" yarn build`, { stdio: "inherit", cwd: ROOT });

    if (!fs.existsSync(BUILD_DIR)) fail("build/ folder not found after yarn build.");

    console.log("📦 Collecting files from build/ ...");
    const files = [];
    function walk(dir, base = "") {
        for (const entry of fs.readdirSync(dir, { withFileTypes: true })) {
            const full = path.join(dir, entry.name);
            const rel = path.posix.join(base, entry.name);
            if (entry.isDirectory()) walk(full, rel);
            else files.push({ full, rel });
        }
    }
    walk(BUILD_DIR);
    console.log(`   Found ${files.length} files.`);

    console.log("☁️  Uploading to Pinata (CIDv1, wrapped directory)...");
    const FormData = require("form-data");
    const form = new FormData();
    for (const f of files) {
        form.append("file", fs.createReadStream(f.full), { filepath: `site/${f.rel}` });
    }
    form.append(
        "pinataOptions",
        JSON.stringify({ cidVersion: 1, wrapWithDirectory: false })
    );
    form.append(
        "pinataMetadata",
        JSON.stringify({ name: `ipfs-menu-${Date.now()}` })
    );

    const fetch = (...a) => import("node-fetch").then(({ default: f }) => f(...a));
    const res = await fetch("https://api.pinata.cloud/pinning/pinFileToIPFS", {
        method: "POST",
        headers: { Authorization: `Bearer ${jwt}` },
        body: form,
    });
    if (!res.ok) {
        const t = await res.text();
        fail("Pinata error " + res.status + ": " + t);
    }
    const data = await res.json();
    const cid = data.IpfsHash;
    const size = data.PinSize;

    console.log("\\n✅ Deploy completato!\\n");
    console.log("   CID (v1):      ", cid);
    console.log("   Dimensione:    ", (size / 1024 / 1024).toFixed(2), "MB");
    console.log("\\n🌐 Anteprime:");
    console.log("   https://gateway.pinata.cloud/ipfs/" + cid);
    console.log("   https://" + cid + ".ipfs.dweb.link");
    console.log("\\n🔗 Per collegarlo al tuo dominio ENS:");
    console.log("   1. Apri https://app.ens.domains");
    console.log("   2. Seleziona il tuo .eth → tab 'Records'");
    console.log("   3. Aggiungi/Modifica 'Content' (contenthash)");
    console.log("   4. Incolla:   ipfs://" + cid);
    console.log("   5. Salva e conferma la transazione MetaMask");
    console.log("\\n🚀 Dopo qualche minuto il sito sarà raggiungibile su:");
    console.log("   https://<tuonome>.eth.limo");
    console.log("   https://<tuonome>.eth (su Brave / wallet con resolver ENS)\\n");
}

main().catch((e) => fail(e.message || String(e)));
