/**
 * Put the Windows FFmpeg that ships with Camxora in `resources/ffmpeg`.
 *
 * The release is pinned by SHA-256. It is a GPL v3 build, run as a separate
 * program; its LICENSE and README (with the source link) ship next to it.
 */
import { execFileSync } from "node:child_process";
import crypto from "node:crypto";
import fs from "node:fs";
import os from "node:os";
import path from "node:path";
import { fileURLToPath } from "node:url";
import zlib from "node:zlib";

const VERSION = "8.1.2";
const SHA256 =
  "db580001caa24ac104c8cb856cd113a87b0a443f7bdf47d8c12b1d740584a2ec";
const URL = `https://github.com/GyanD/codexffmpeg/releases/download/${VERSION}/ffmpeg-${VERSION}-essentials_build.zip`;
const FILES = {
  "bin/ffmpeg.exe": "ffmpeg.exe",
  "bin/ffprobe.exe": "ffprobe.exe",
  LICENSE: "LICENSE",
  "README.txt": "README.txt",
};

const target = path.resolve(
  path.dirname(fileURLToPath(import.meta.url)),
  "..",
  "resources",
  "ffmpeg",
);
const marker = path.join(target, "VERSION");

/** Read the wanted files of a plain (non-ZIP64) archive. */
function unzip(zip) {
  const end = zip.lastIndexOf(Buffer.from("PK\x05\x06", "latin1"));
  if (end < 0) throw new Error("The FFmpeg archive is not readable.");
  const found = new Map();
  let at = zip.readUInt32LE(end + 16);
  for (let left = zip.readUInt16LE(end + 10); left > 0; left -= 1) {
    const method = zip.readUInt16LE(at + 10);
    const size = zip.readUInt32LE(at + 20);
    const nameLength = zip.readUInt16LE(at + 28);
    const local = zip.readUInt32LE(at + 42);
    const name = zip.toString("utf8", at + 46, at + 46 + nameLength);
    const wanted = FILES[name.split("/").slice(1).join("/")];
    if (wanted) {
      const start =
        local +
        30 +
        zip.readUInt16LE(local + 26) +
        zip.readUInt16LE(local + 28);
      const data = zip.subarray(start, start + size);
      found.set(wanted, method === 0 ? data : zlib.inflateRawSync(data));
    }
    at +=
      46 + nameLength + zip.readUInt16LE(at + 30) + zip.readUInt16LE(at + 32);
  }
  for (const name of Object.values(FILES)) {
    if (!found.get(name)?.length)
      throw new Error(`The FFmpeg archive has no ${name}.`);
  }
  return found;
}

const ready =
  fs.existsSync(marker) &&
  fs.readFileSync(marker, "utf8").trim() === SHA256 &&
  Object.values(FILES).every((name) => fs.existsSync(path.join(target, name)));
if (ready) {
  console.log(`FFmpeg ${VERSION} is ready.`);
} else {
  const temporary = fs.mkdtempSync(path.join(os.tmpdir(), "camxora-ffmpeg-"));
  try {
    const archive = path.join(temporary, "ffmpeg.zip");
    console.log(`Downloading FFmpeg ${VERSION}…`);
    // curl ships with Windows and, unlike fetch, follows the proxy settings.
    execFileSync("curl", ["-fsSL", "--retry", "3", "-o", archive, URL], {
      stdio: "inherit",
    });
    const zip = fs.readFileSync(archive);
    const digest = crypto.createHash("sha256").update(zip).digest("hex");
    if (digest !== SHA256)
      throw new Error(`FFmpeg checksum mismatch: ${digest}`);
    fs.mkdirSync(target, { recursive: true });
    for (const [name, data] of unzip(zip))
      fs.writeFileSync(path.join(target, name), data);
    fs.writeFileSync(marker, `${SHA256}\n`);
    console.log(`FFmpeg ${VERSION} saved in ${target}`);
  } finally {
    fs.rmSync(temporary, { recursive: true, force: true });
  }
}
