/**
 * Speed-up helpers for IPFS-hosted media.
 *
 * Pinata's public gateway (gateway.pinata.cloud) is slow on the free plan.
 *
 * IMPORTANT: subdomain gateways (https://<cid>.ipfs.dweb.link) only work with
 * CIDv1 (base32 lowercase, starts with "bafy..."). CIDv0 (starts with "Qm..."
 * and is base58 with mixed case) CANNOT be used as a subdomain because DNS
 * hostnames are case-insensitive. For Qm... CIDs we use path-based gateways.
 */

const PINATA_GATEWAY_RE = /^https?:\/\/[^/]*pinata[^/]*\/ipfs\/([a-zA-Z0-9]+)(\/.*)?$/i;
const IPFS_PATH_RE = /^https?:\/\/[^/]+\/ipfs\/([a-zA-Z0-9]+)(\/.*)?$/i;

const isCidV1 = (cid) => /^baf[a-z2-7]+$/.test(cid); // base32 lowercase

const SUBDOMAIN_GATEWAY = (cid, rest = "") => `https://${cid}.ipfs.dweb.link${rest || ""}`;
const PATH_GATEWAY_HOSTS = ["https://ipfs.io", "https://4everland.io", "https://dweb.link"];

export function fastIpfsUrl(url) {
    if (!url) return url;
    const m = url.match(PINATA_GATEWAY_RE) || url.match(IPFS_PATH_RE);
    if (!m) return url;
    const [, cid, rest = ""] = m;
    if (isCidV1(cid)) {
        // CIDv1 → use fast subdomain gateway (Cloudflare CDN)
        return SUBDOMAIN_GATEWAY(cid, rest);
    }
    // CIDv0 (Qm...) → use path-based gateway, ipfs.io is reliable and free
    return `${PATH_GATEWAY_HOSTS[0]}/ipfs/${cid}${rest}`;
}

/** Preload an array of image URLs so they are cached when rendered. */
export function preloadImages(urls = []) {
    for (const u of urls) {
        if (!u) continue;
        const img = new Image();
        img.decoding = "async";
        img.src = fastIpfsUrl(u);
    }
}
