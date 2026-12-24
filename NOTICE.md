# Notice

`hivemind/templates/*.png`, `hivemind/templates/boost/*.png`, the hive and spawn colours in `hivemind/vision.py`, and the walk-path tile counts in `hivemind/game.py` come from [Natro Macro](https://github.com/NatroTeam/NatroMacro), which is licensed GPL-3.0. Because of that, this project is GPL-3.0 as well if you ever share it.

`models/tokens_hivemind.onnx` (duped tokens) and `models/field_hivemind.onnx` (field outline) are Hive Mind's own models, trained on hand-checked Bee Swarm Simulator gameplay frames, starting from [Ultralytics](https://github.com/ultralytics/ultralytics) YOLO11n weights, which are licensed AGPL-3.0. They run with [ONNX Runtime](https://github.com/microsoft/onnxruntime) (MIT).

`models/PP-OCRv6_det_small.onnx` and `models/PP-OCRv6_rec_small_en.onnx` (text reading) are [PaddleOCR](https://github.com/PaddlePaddle/PaddleOCR) PP-OCRv6 models by Baidu, as converted to ONNX and published in [RapidOCR](https://github.com/RapidAI/RapidOCR) 3.10.1, both licensed Apache-2.0. The reading model was cut down to English letters for Hive Mind (only its last layer changed).

`models/bss_rec.onnx` and `models/bss_det.onnx` (text reading, the "Hive Mind" choice) are Hive Mind's own text reader and line finder, trained from scratch on Bee Swarm Simulator screenshots and hand-checked text lines (labelled with help from the PaddleOCR models above).

`hivemind/data/beequip_stats.json` (beequip numbers) comes from the [Bee Swarm Simulator Wiki](https://bee-swarm-simulator.fandom.com/wiki/Beequip) (CC BY-SA), converted to JSON with one value corrected. The recommendations in `hivemind/data/beequip_guide.json` are written in our own words from the community guides and videos listed in that file under "sources".
