import React, { useMemo, useState } from "react";
import { Dialog, DialogContent } from "../components/ui/dialog";
import { X } from "lucide-react";
import IpfsImage from "./IpfsImage";

const VIDEO_GATEWAY_HOSTS = [
    "https://dweb.link",
    "https://ipfs.io",
    "https://4everland.io",
    "https://w3s.link",
];

const extractCid = (url) => {
    if (!url) return null;
    const m = url.match(/\/ipfs\/([a-zA-Z0-9]+)(\/.*)?$/) || url.match(/^https?:\/\/([a-z0-9]+)\.ipfs\./i);
    return m ? m[1] : null;
};

const buildVideoSources = (url) => {
    const cid = extractCid(url);
    if (!cid) return [url];
    return VIDEO_GATEWAY_HOSTS.map((g) => `${g}/ipfs/${cid}`);
};

const MediaModal = ({ media, onClose }) => {
    const sources = useMemo(() => media?.type === "video" ? buildVideoSources(media.url) : [], [media]);
    const [srcIdx, setSrcIdx] = useState(0);

    if (!media) return null;
    const currentVideoSrc = sources[srcIdx] || media.url;

    return (
        <Dialog open={!!media} onOpenChange={(o) => !o && onClose()}>
            <DialogContent
                className="max-w-3xl p-0 overflow-hidden border-[#E5DDCB] bg-[#1C1C1A]"
                data-testid="media-modal"
            >
                <button
                    onClick={onClose}
                    className="absolute top-3 right-3 z-10 p-2 bg-white/10 hover:bg-white/20 rounded-sm text-white"
                    data-testid="media-modal-close"
                >
                    <X className="w-4 h-4" />
                </button>
                {media.type === "image" ? (
                    <IpfsImage src={media.url} alt={media.name} className="w-full h-auto max-h-[80vh] object-contain" />
                ) : (
                    <video
                        key={currentVideoSrc}
                        src={currentVideoSrc}
                        controls
                        autoPlay
                        playsInline
                        preload="metadata"
                        onError={() => {
                            if (srcIdx < sources.length - 1) {
                                console.warn("[video] failed on", currentVideoSrc, "→ trying next gateway");
                                setSrcIdx(srcIdx + 1);
                            }
                        }}
                        className="w-full h-auto max-h-[80vh] bg-black"
                        data-testid="media-modal-video"
                    />
                )}
                <div className="p-4 bg-[#1C1C1A] text-white">
                    <div className="font-serif-display text-xl">{media.name}</div>
                </div>
            </DialogContent>
        </Dialog>
    );
};

export default MediaModal;
