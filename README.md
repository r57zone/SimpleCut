[![EN](https://user-images.githubusercontent.com/9499881/33184537-7be87e86-d096-11e7-89bb-f3286f752bc6.png)](https://github.com/r57zone/SimpleCut/)
[![RU](https://user-images.githubusercontent.com/9499881/27683795-5b0fbac6-5cd8-11e7-929c-057833e01fb1.png)](https://github.com/r57zone/SimpleCut/blob/master/README.RU.md)
# SimpleCut
A simple and convenient video editor. Trim and arrange video clips, add music, text, effects, and transitions. Create your own videos without a steep learning curve. Powered by [FFmpeg](https://ffmpeg.org).

## Features
- **Editing:** multiple video and audio tracks, splitting, moving and trimming clips, magnetic snapping, undo and redo.
- **Image editing:** cropping, rotation, speed adjustment, scaling, and color correction.
- **Effects:** VHS, blur, shake, wave, fade in and fade out.
- **Transitions:** Crossfade, Wipe, Push, Smooth Zoom, and Glitch.
- **Filters:** object removal, chroma key (green screen), sharpening, denoising, and video stabilization.
- **Text:** add titles with customizable fonts, colors, outlines, backgrounds, shadows, and animations.
- **Animation export:** export selected clips as GIF, MP4, and WebM, including seamless loops.
- **Hardware acceleration:** encoding support via NVIDIA NVENC, Intel Quick Sync, AMD AMF, and Apple VideoToolbox.
- **Multilingual interface:** 13 languages: English, Russian, Simplified Chinese, Traditional Chinese, Spanish, Brazilian Portuguese, French, German, Japanese, Arabic, Italian, Korean, and Turkish.

## Screenshots
[![Screenshot](https://github.com/user-attachments/assets/fd9aac9e-d3a2-4e9c-85f2-b631c65b5816)](https://github.com/user-attachments/assets/784365c7-89be-4d9f-a024-8f3d42bd30c3)

## Download
>Supported platforms: Windows 10, 11, Linux, and MacOS.

**[Download](https://github.com/r57zone/SimpleCut/releases)**

### Running on Linux and MacOS
1. Download the `SimpleCut.Python` archive.

2. Install [Python 3.9+](https://www.python.org/) and FFmpeg:
   - **MacOS:** `brew install ffmpeg`
   - **Linux:** `sudo apt install ffmpeg` (or the equivalent command for your distribution).

3. Install the dependencies:

   ```bash
   pip install -r requirements.txt
   ```

4. Run the editor:

   ```bash
   python simplecut.pyw
   ```

## Report a Bug
If an error occurs during video export, the editor fails to render a file, or the export process gets stuck, create a GitHub [Issue](https://github.com/r57zone/SimpleCut/issues) and attach:

- The log file (`.log`) — enable the **Log** option in the video export window.
- The project file (`.scprj`) where the issue occurred.

This will help identify the cause of the problem and fix it.

## Credits
- [ChatGPT](https://chatgpt.com) — for the initial prototype and icon.
- [Qwen AI](https://chat.qwen.ai) — for project improvements.
- [Claude AI](https://claude.ai) — for the final refinements.
- [FFmpeg](https://ffmpeg.org) — for video and audio processing tools.
- [Python](https://www.python.org) and [PySide6](https://doc.qt.io/qtforpython-6/) — for the technologies used to build the project.

## Feedback

`r57zone@gmail.com`