// Zero-chrome Audience Stage (/stage) bootstrap for Zoom Window Share & OBS Virtual Camera.

import { BoardView } from "./board_view.js";
import { SlateStore } from "./ws_client.js";

const store = new SlateStore();
new BoardView(store, { isStage: true });
store.connect();
