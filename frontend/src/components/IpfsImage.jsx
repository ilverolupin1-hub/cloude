import React, { useState, useMemo } from "react";

// Public IPFS gateways used as cascade fallback when one fails (iOS Safari +
// eth.limo + ad-blockers sometimes block Pinata's gateway).
// We start from the fastest CDN-backed one and progressively fall back.
const FALLBACK_HOSTS = [
    "https://dweb.link",
    "https://ipfs.io",
    "https://cloudflare-ipfs.com",
    "https://4everland.io",
    "https://gateway.pinata.cloud",
];

const IPFS_RE = /^https?:\/\/[^/]+\/ipfs\/([a-zA-Z0-9]+)(\/.*)?$/i;
const isCidV1 = (cid) => /^baf[a-z2-7]+$/.test(cid);

// Given any IPFS URL or raw CID, return an ordered list of candidate URLs.
function buildCandidates(input) {
    if (!input) return [];
    // Raw CID
    if (!input.startsWith("http")) {
        return FALLBACK_HOSTS.map((h) => `${h}/ipfs/${input}`);
    }
    const m = input.match(IPFS_RE);
    if (!m) return [input];
    const [, cid, rest = ""] = m;
    const list = [];
    if (isCidV1(cid)) {
        list.push(`https://${cid}.ipfs.dweb.link${rest}`); // fastest CDN subdomain
    }
    for (const h of FALLBACK_HOSTS) {
        list.push(`${h}/ipfs/${cid}${rest}`);
    }
    // ensure original is also tried last
    if (!list.includes(input)) list.push(input);
    return list;
}

/**
 * <IpfsImage src=... /> — resilient image that cascades through public
 * IPFS gateways when the current one fails. Drop-in replacement for <img>.
 */
const IpfsImage = ({ src, fallback = null, onAllFailed, ...props }) => {
    const candidates = useMemo(() => buildCandidates(src), [src]);
    // Reset cascade when src changes (key on candidates length to bust stale state)
    const [state, setState] = useState({ idx: 0, allFailed: false, key: candidates.join("|") });
    const currentKey = candidates.join("|");
    if (state.key !== currentKey && (state.idx !== 0 || state.allFailed)) {
        setState({ idx: 0, allFailed: false, key: currentKey });
    }
    const { idx, allFailed } = state;

    const handleError = () => {
        setState((prev) => {
            if (prev.idx + 1 < candidates.length) {
                return { ...prev, idx: prev.idx + 1 };
            }
            if (!prev.allFailed && typeof onAllFailed === "function") onAllFailed();
            return { ...prev, allFailed: true };
        });
    };

    if (allFailed) return fallback;
    if (!candidates.length) return fallback;

    return (
        <img
            alt={props.alt || ""}
            src={candidates[idx]}
            onError={handleError}
            referrerPolicy="no-referrer"
            {...props}
        />
    );
};

export default IpfsImage;
