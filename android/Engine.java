package io.github.myfedoraaccstar.sabr;

import ai.onnxruntime.*;
import java.io.*;
import java.net.HttpURLConnection;
import java.net.URL;
import java.nio.*;
import java.security.MessageDigest;
import java.util.*;
import java.util.function.DoubleConsumer;

/** The two speech models, run by the phone's processor on several cores. No Android classes, so a computer can test it. */
final class Engine {
    // name -> address, SHA-256, size; the same pinned files as web/asr.js
    private static final Map<String, String[]> MODELS = new HashMap<>();
    static {
        MODELS.put("live", new String[]{"https://huggingface.co/Abdou/quran-asr-small/resolve/8671b275faf7169c20d2c852520a056c4c4b8cfa/model.int8.onnx",
                "88f9df290d57b8890275d79187b77515aeeb12626a42bc76cbd0f8bfcaff00f0", "36081762"});
        MODELS.put("harakat", new String[]{"https://huggingface.co/mrmuminov/quran-fastconformer-ctc-ar/resolve/8610befc93003013c54570f3c0b5319111dc0d35/onnx/model_int8.onnx",
                "acfecea696b8ab2e99cf40cd7463bc3a4e323a4771dd7e54db372d076d51a97c", "173847393"});
    }

    static final class Output { float[] data; long[] dims; long length; }

    private final File dir;
    private final Map<String, OrtSession> sessions = new java.util.concurrent.ConcurrentHashMap<>();

    Engine(File dir) { this.dir = dir; }

    private File file(String name) { return new File(dir, name + ".onnx"); }

    boolean has(String name) { return MODELS.containsKey(name) && file(name).isFile(); }

    /** Downloads the model if needed (to a .part file until its checksum matches), then opens it. */
    void load(String name, DoubleConsumer progress) throws Exception {
        String[] model = MODELS.get(name);
        if (model == null) throw new IllegalArgumentException("unknown model");
        if (sessions.containsKey(name)) return;
        if (!file(name).isFile()) download(model, file(name), progress);
        int cores = Runtime.getRuntime().availableProcessors();
        try (OrtSession.SessionOptions options = new OrtSession.SessionOptions()) {
            // the harakat model leaves room for the live one
            options.setIntraOpNumThreads(Math.max(1, Math.min(4, name.equals("live") ? cores : cores / 2)));
            sessions.put(name, OrtEnvironment.getEnvironment().createSession(file(name).getPath(), options));
        }
    }

    static void download(String[] model, File to, DoubleConsumer progress) throws Exception {
        File part = new File(to.getPath() + ".part");
        HttpURLConnection http = (HttpURLConnection) new URL(model[0]).openConnection();
        http.setConnectTimeout(30000);
        http.setReadTimeout(60000);
        MessageDigest sha = MessageDigest.getInstance("SHA-256");
        long size = Long.parseLong(model[2]), at = 0, shown = 0;
        try {
            if (http.getResponseCode() != 200) throw new IOException("error " + http.getResponseCode());
            try (InputStream in = http.getInputStream(); OutputStream out = new FileOutputStream(part)) {
                byte[] block = new byte[1 << 16];
                for (int n; (n = in.read(block)) > 0; ) {
                    if ((at += n) > size) throw new IOException("unexpected file");
                    out.write(block, 0, n);
                    sha.update(block, 0, n);
                    if (at - shown > size / 100 || at == size) progress.accept((double) (shown = at) / size);
                }
            }
            StringBuilder sum = new StringBuilder();
            for (byte b : sha.digest()) sum.append(String.format("%02x", b));
            if (!sum.toString().equals(model[1])) throw new IOException("the download was damaged");
            if (!part.renameTo(to)) throw new IOException("the model could not be saved");
        } finally {
            part.delete();
            http.disconnect();
        }
    }

    /** features: little-endian floats, [1, frames, 80] for the live model and [1, 80, frames] for harakat. */
    Output run(String name, byte[] features, int frames) throws OrtException {
        OrtSession session = sessions.get(name);
        if (session == null) throw new IllegalStateException("the model is not open");
        if (frames < 1 || features.length != frames * 320) throw new IllegalArgumentException("bad audio features");
        boolean live = name.equals("live");
        ByteBuffer bytes = ByteBuffer.allocateDirect(features.length).order(ByteOrder.nativeOrder());
        bytes.asFloatBuffer().put(ByteBuffer.wrap(features).order(ByteOrder.LITTLE_ENDIAN).asFloatBuffer());
        OrtEnvironment env = OrtEnvironment.getEnvironment();
        try (OnnxTensor x = OnnxTensor.createTensor(env, bytes.asFloatBuffer(), live ? new long[]{1, frames, 80} : new long[]{1, 80, frames});
             OnnxTensor n = OnnxTensor.createTensor(env, LongBuffer.wrap(new long[]{frames}), new long[]{1})) {
            Map<String, OnnxTensor> feeds = new HashMap<>();
            feeds.put(live ? "x" : "features", x);
            feeds.put(live ? "x_lens" : "lengths", n);
            try (OrtSession.Result result = session.run(feeds)) {
                OnnxTensor y = (OnnxTensor) result.get(0), length = (OnnxTensor) result.get(1);
                Output out = new Output();
                out.dims = y.getInfo().getShape();
                out.length = length.getLongBuffer().get(0);
                FloatBuffer values = y.getFloatBuffer();
                out.data = new float[values.remaining()];
                values.get(out.data);
                return out;
            }
        }
    }
}
