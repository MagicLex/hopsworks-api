# Pretrained models in the page

The first screen of an app whose request needs a model (`/hops` Pieces, step 0) runs a pretrained
model in the user's browser: it answers in seconds, with nothing trained or served. The files are
vendored into `static/vendor/` (the app loads no CDN), pinned to the versions below. The app names
the model in one short line ("Pretrained hand model, in your browser").

| Task | Package (licence) | Model file |
|---|---|---|
| Hand landmarks (21 points a hand), finger counts | `@mediapipe/tasks-vision@1.2.3` (Apache-2.0) | `hand_landmarker/hand_landmarker/float16/1/hand_landmarker.task` (7.8 MB) |
| Hand gestures: Closed_Fist, Open_Palm, Pointing_Up, Thumb_Down, Thumb_Up, Victory, ILoveYou | same | `gesture_recognizer/gesture_recognizer/float16/1/gesture_recognizer.task` (8.4 MB) |
| Face landmarks | same | `face_landmarker/face_landmarker/float16/1/face_landmarker.task` (3.8 MB) |
| Body pose | same | `pose_landmarker/pose_landmarker_lite/float16/1/pose_landmarker_lite.task` (5.8 MB) |
| Objects (80 COCO classes) | same | `object_detector/efficientdet_lite0/float16/1/efficientdet_lite0.tflite` (7.3 MB) |
| Text or image labels | `@huggingface/transformers@4.3.2` (Apache-2.0) | an ONNX model of the Hub (`hops model search`), its files under `static/models/<id>/` |

A model served from Hopsworks instead (the system path): `hops skills info hops-online-inference references/pretrained-hub.md`.

Model files come from `https://storage.googleapis.com/mediapipe-models/<path above>`.

## Vendor MediaPipe

The package, then the model file of each task the app runs (only those), under `static/models/`:

```bash
cd apps/<name>/static && mkdir -p vendor/mediapipe/wasm models
curl -sfL https://registry.npmjs.org/@mediapipe/tasks-vision/-/tasks-vision-1.2.3.tgz | tar -xz -C /var/tmp
cp /var/tmp/package/vision_bundle.mjs vendor/mediapipe/ && cp /var/tmp/package/wasm/* vendor/mediapipe/wasm/
M=https://storage.googleapis.com/mediapipe-models
curl -sfL -o models/hand_landmarker.task $M/hand_landmarker/hand_landmarker/float16/1/hand_landmarker.task          # HandLandmarker
curl -sfL -o models/gesture_recognizer.task $M/gesture_recognizer/gesture_recognizer/float16/1/gesture_recognizer.task  # GestureRecognizer
curl -sfL -o models/face_landmarker.task $M/face_landmarker/face_landmarker/float16/1/face_landmarker.task          # FaceLandmarker
curl -sfL -o models/pose_landmarker_lite.task $M/pose_landmarker/pose_landmarker_lite/float16/1/pose_landmarker_lite.task  # PoseLandmarker
curl -sfL -o models/efficientdet_lite0.tflite $M/object_detector/efficientdet_lite0/float16/1/efficientdet_lite0.tflite  # ObjectDetector
```

The task class and its file go together: a `GestureRecognizer` loads `models/gesture_recognizer.task`,
never the hand landmarker's file.

## Webcam, landmarks and a finger count

```js
import { FilesetResolver, HandLandmarker } from "./vendor/mediapipe/vision_bundle.mjs";

const files = await FilesetResolver.forVisionTasks(new URL("./vendor/mediapipe/wasm", import.meta.url).href);
const hands = await HandLandmarker.createFromOptions(files, {
  baseOptions: { modelAssetPath: new URL("./models/hand_landmarker.task", import.meta.url).href },
  runningMode: "VIDEO", numHands: 1,
});
const video = document.querySelector("video");
video.srcObject = await navigator.mediaDevices.getUserMedia({ video: true });
await video.play();

// A finger is up when its tip is above its middle joint; the thumb when its tip is further out than its joint.
function count(p, handedness) {
  const up = [[8, 6], [12, 10], [16, 14], [20, 18]].filter(([tip, pip]) => p[tip].y < p[pip].y).length;
  const thumb = handedness === "Right" ? p[4].x < p[3].x : p[4].x > p[3].x;
  return up + (thumb ? 1 : 0);
}

function frame() {
  const r = hands.detectForVideo(video, performance.now());
  if (r.landmarks.length) show(count(r.landmarks[0], r.handedness[0][0].categoryName), r.landmarks[0]);
  requestAnimationFrame(frame);
}
requestAnimationFrame(frame);
```

The same 21 landmarks are the input of a model the system path trains later: keep the call that
reads them in one function, so the switch onto the deployment sends `r.landmarks[0]` flattened
(63 numbers) to `api/predict` and changes nothing else.

The gesture recognizer is the same shape, on its own model file:

```js
import { FilesetResolver, GestureRecognizer } from "./vendor/mediapipe/vision_bundle.mjs";

const gestures = await GestureRecognizer.createFromOptions(files, {
  baseOptions: { modelAssetPath: new URL("./models/gesture_recognizer.task", import.meta.url).href },
  runningMode: "VIDEO", numHands: 1,
});
const r = gestures.recognizeForVideo(video, performance.now());
if (r.gestures.length) show(r.gestures[0][0].categoryName, r.landmarks[0]);
```

The Preview frame allows the camera. `look` has no camera: check the page on a still image
(`detect(image)` in `runningMode: "IMAGE"`) or check that it loads and asks for the camera.
