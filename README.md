<div align="center">

# CTI Offline Media Redactor

**100% Local, Zero-Network Image & Video Redaction Utility for CTI & OSINT Workflows**

[![Release](https://img.shields.io/github/v/release/Zuhaib-Tsi/cti-redactor?style=for-the-badge&color=007AFF)](https://github.com/Zuhaib-Tsi/cti-redactor/releases/latest)
[![License: MIT](https://img.shields.io/badge/License-MIT-green.svg?style=for-the-badge)](LICENSE)
[![Offline](https://img.shields.io/badge/OpSec-100%25%20Offline-15803D?style=for-the-badge)](#opsec-guarantees)

[Download for macOS & Windows](https://github.com/Zuhaib-Tsi/cti-redactor/releases/latest) • [Features](#features) • [First-Launch Guide](#first-launch-guide)

</div>

---

## Features

* **100% Offline AI Auto-Detection:** Local ONNX-powered NSFW and face detection with adjustable confidence thresholds and aggressive mode.
* **Unified Image & Video Workspace:** Open or paste (`Cmd+V` / `Ctrl+V`) images and videos directly into the canvas with built-in playback, frame scrubbing, zoom, and pan.
* **2-Pass Fast-Video Redaction:** Bidirectional temporal coverage eliminates motion-blur flickers and split-second leaks on fast-moving captures.
* **Manual Redaction & Callouts:** Solid Black, Gaussian Blur, Pixelate, plus Red Highlight Boxes and Numbered Step Badges (`1, 2, 3...`) for reports.
* **Hold-to-Peek Verification:** Hold `Space` to inspect the unredacted original underneath before exporting.
* **Batch Folder Mode:** Sanitize entire folders of evidence screenshots in one pass.

---

## OpSec Guarantees

* **Zero network or API calls** — safe for air-gapped and sensitive investigations.
* **Automatic EXIF & metadata stripping** on every exported or copied image.
* **Non-destructive workflow** — original evidence files are never overwritten.

---

## First-Launch Guide (No Python Required)

Download the latest build from the **[Releases](https://github.com/Zuhaib-Tsi/cti-redactor/releases/latest)** page:

### macOS (Apple Silicon)
1. Download and unzip **`CTI-Redactor-macOS-AppleSilicon.zip`**, then drag **`CTI Redactor.app`** into **Applications**.
2. On first launch, macOS will show an unverified developer warning — click **Done** (do *not* move to Bin).
3. Open **System Settings → Privacy & Security**, scroll to **Security**, and click **Open Anyway**.

### Windows
1. Download **`CTI-Redactor-Windows.exe`** and double-click to run.
2. If Windows SmartScreen appears, click **More info → Run anyway**.

---

## Run from Source (Developers)

```bash
git clone [https://github.com/Zuhaib-Tsi/cti-redactor.git](https://github.com/Zuhaib-Tsi/cti-redactor.git)
cd cti-redactor
pip install -r requirements.txt
python cti_
