"""One-off script: generate IL VERO PINKO logo with Gemini Nano Banana, then upload to Pinata."""
import asyncio
import os
import base64
import sys
from dotenv import load_dotenv
from emergentintegrations.llm.chat import LlmChat, UserMessage, ImageContent

load_dotenv()
sys.path.insert(0, "/app/backend")
from pinata import upload_to_ipfs  # noqa: E402

PROMPT = (
    "Premium luxury brand logo, ultra high resolution, transparent background. "
    "Centered composition: ornate circular medallion at the top containing two stylized characters "
    "with a large green cannabis leaf in the middle, framed with delicate gold ornamental vines and leaves. "
    "Below the medallion: large bold serif text 'IL VERO PINKO' written in a glamorous diamond-and-rose-gold "
    "encrusted style. Each letter is fully covered in tightly-packed sparkling pink diamonds and rose gold "
    "framing with reflective gleam. A small ornate diamond gem decoration sits at the bottom under the text. "
    "Style: opulent, jeweled, glossy, very sharp, professional vector-style logo, like a high-end jewelry brand. "
    "Make sure: TRANSPARENT BACKGROUND (no purple, no color behind), only the logo itself. "
    "Sharp clean edges. Letters readable and aligned. Centered on a 1024x1024 square."
)


async def main():
    api_key = os.getenv("EMERGENT_LLM_KEY")
    if not api_key:
        raise SystemExit("EMERGENT_LLM_KEY missing in .env")
    chat = LlmChat(
        api_key=api_key,
        session_id="logo-gen-pinko-2026",
        system_message="You generate logo images in PNG with transparent background.",
    )
    chat.with_model("gemini", "gemini-3.1-flash-image-preview").with_params(modalities=["image", "text"])
    msg = UserMessage(text=PROMPT)
    text, images = await chat.send_message_multimodal_response(msg)
    print("Text:", (text or "")[:200])
    if not images:
        raise SystemExit("No images returned")
    img = images[0]
    print("MIME:", img.get("mime_type"))
    data = base64.b64decode(img["data"])
    out_path = "/tmp/pinko_generated.png"
    with open(out_path, "wb") as f:
        f.write(data)
    print(f"Saved {out_path}, {len(data)} bytes")
    # Upload to Pinata
    res = await upload_to_ipfs(data, "il_vero_pinko_generated.png", "image/png")
    print("Pinata CID:", res["cid"])


if __name__ == "__main__":
    asyncio.run(main())
