package com.jarvis.companion;

/**
 * JNI wrapper for embedded llama.cpp (libjarvis_llama.so, ARM64-v8a).
 * Runs downloaded Gemma / GGUF models directly inside Jarvis Companion
 * with zero external servers (no Ollama, no Termux required).
 */
public final class NativeLlama {
    private static final boolean LOADED;

    static {
        boolean ok = false;
        try {
            System.loadLibrary("jarvis_llama");
            ok = true;
        } catch (UnsatisfiedLinkError ignored) {
            ok = false;
        }
        LOADED = ok;
    }

    private NativeLlama() {}

    public static boolean isAvailable() {
        return LOADED;
    }

    public static native boolean nativeLoadModel(String modelPath, int nCtx, int nThreads);
    public static native boolean nativeIsLoaded();
    public static native String nativeGetModelPath();
    public static native String nativeGenerate(String systemPrompt, String userPrompt, int maxTokens, float temperature);
    public static native void nativeUnload();
}
