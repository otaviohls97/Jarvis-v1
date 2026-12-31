#include <jni.h>
#include <android/log.h>

#include <mutex>
#include <string>
#include <vector>
#include <algorithm>
#include <cstring>

#include "llama.h"

#define LOG_TAG "JarvisLlama"
#define LOGI(...) __android_log_print(ANDROID_LOG_INFO,  LOG_TAG, __VA_ARGS__)
#define LOGE(...) __android_log_print(ANDROID_LOG_ERROR, LOG_TAG, __VA_ARGS__)

namespace {
std::mutex g_mutex;
bool g_backend_ready = false;
llama_model * g_model = nullptr;
llama_context * g_ctx = nullptr;
std::string g_model_path;

void ensure_backend() {
    if (!g_backend_ready) {
        llama_backend_init();
        g_backend_ready = true;
    }
}

void unload_locked() {
    if (g_ctx) {
        llama_free(g_ctx);
        g_ctx = nullptr;
    }
    if (g_model) {
        llama_model_free(g_model);
        g_model = nullptr;
    }
    g_model_path.clear();
}

std::string jstr_to_utf8(JNIEnv * env, jstring js) {
    if (!js) return "";
    const char * chars = env->GetStringUTFChars(js, nullptr);
    if (!chars) return "";
    std::string out(chars);
    env->ReleaseStringUTFChars(js, chars);
    return out;
}

bool do_load_model(const std::string & path, int n_ctx, int n_threads) {
    std::lock_guard<std::mutex> lock(g_mutex);
    ensure_backend();
    if (path.empty()) return false;
    if (g_model && g_ctx && g_model_path == path) {
        return true;
    }
    unload_locked();

    llama_model_params mparams = llama_model_default_params();
    g_model = llama_model_load_from_file(path.c_str(), mparams);
    if (!g_model) {
        LOGE("Failed to load GGUF model: %s", path.c_str());
        return false;
    }

    llama_context_params cparams = llama_context_default_params();
    cparams.n_ctx = static_cast<uint32_t>(std::max(512, std::min(4096, n_ctx)));
    int threads = std::max(1, std::min(8, n_threads));
    cparams.n_threads = threads;
    cparams.n_threads_batch = threads;

    g_ctx = llama_init_from_model(g_model, cparams);
    if (!g_ctx) {
        LOGE("Failed to initialize llama context for: %s", path.c_str());
        llama_model_free(g_model);
        g_model = nullptr;
        return false;
    }

    g_model_path = path;
    LOGI("Loaded GGUF model: %s (n_ctx=%u, threads=%d)", path.c_str(), cparams.n_ctx, threads);
    return true;
}

std::string format_gemma_prompt(const std::string & sys, const std::string & user) {
    std::string prompt;
    if (!sys.empty()) {
        prompt += "<start_of_turn>user\n" + sys + "\n\n" + user + "<end_of_turn>\n<start_of_turn>model\n";
    } else {
        prompt += "<start_of_turn>user\n" + user + "<end_of_turn>\n<start_of_turn>model\n";
    }
    return prompt;
}

std::string do_generate(const std::string & sys_prompt, const std::string & user_prompt,
                        int max_tokens, float temperature) {
    std::lock_guard<std::mutex> lock(g_mutex);
    if (!g_model || !g_ctx) {
        return "";
    }

    const llama_vocab * vocab = llama_model_get_vocab(g_model);
    std::string full_prompt = format_gemma_prompt(sys_prompt, user_prompt);

    const int n_prompt_est = -llama_tokenize(
        vocab, full_prompt.c_str(), static_cast<int32_t>(full_prompt.size()),
        nullptr, 0, true, true
    );
    if (n_prompt_est <= 0) {
        LOGE("Tokenization sizing failed");
        return "";
    }

    std::vector<llama_token> tokens(static_cast<size_t>(n_prompt_est));
    const int n_tokens = llama_tokenize(
        vocab, full_prompt.c_str(), static_cast<int32_t>(full_prompt.size()),
        tokens.data(), static_cast<int32_t>(tokens.size()), true, true
    );
    if (n_tokens < 0) {
        LOGE("Tokenization failed");
        return "";
    }
    tokens.resize(static_cast<size_t>(n_tokens));

    llama_memory_clear(llama_get_memory(g_ctx), true);

    llama_batch batch = llama_batch_get_one(tokens.data(), static_cast<int32_t>(tokens.size()));
    if (llama_decode(g_ctx, batch) != 0) {
        LOGE("Initial prompt decode failed");
        return "";
    }

    auto sparams = llama_sampler_chain_default_params();
    llama_sampler * smpl = llama_sampler_chain_init(sparams);
    if (temperature > 0.01f) {
        llama_sampler_chain_add(smpl, llama_sampler_init_top_k(40));
        llama_sampler_chain_add(smpl, llama_sampler_init_top_p(0.92f, 1));
        llama_sampler_chain_add(smpl, llama_sampler_init_temp(temperature));
        llama_sampler_chain_add(smpl, llama_sampler_init_dist(LLAMA_DEFAULT_SEED));
    } else {
        llama_sampler_chain_add(smpl, llama_sampler_init_greedy());
    }

    const int limit = std::max(16, std::min(512, max_tokens));
    std::string output;
    char piece_buf[256];

    for (int i = 0; i < limit; ++i) {
        llama_token next = llama_sampler_sample(smpl, g_ctx, -1);
        if (llama_vocab_is_eog(vocab, next)) {
            break;
        }
        int n = llama_token_to_piece(vocab, next, piece_buf, sizeof(piece_buf), 0, true);
        if (n > 0) {
            output.append(piece_buf, static_cast<size_t>(n));
            if (output.find("<end_of_turn>") != std::string::npos) {
                output.erase(output.find("<end_of_turn>"));
                break;
            }
        }
        batch = llama_batch_get_one(&next, 1);
        if (llama_decode(g_ctx, batch) != 0) {
            LOGE("Token decode failed at step %d", i);
            break;
        }
    }

    llama_sampler_free(smpl);

    // Trim leading/trailing whitespace
    size_t start = output.find_first_not_of(" \t\r\n");
    if (start == std::string::npos) return "";
    size_t end = output.find_last_not_of(" \t\r\n");
    return output.substr(start, end - start + 1);
}

} // namespace

#define EXPORT_JNI(RET, PKG, NAME) \
    extern "C" JNIEXPORT RET JNICALL Java_com_jarvis_##PKG##_NativeLlama_##NAME

#define DEFINE_BINDINGS(PKG) \
EXPORT_JNI(jboolean, PKG, nativeLoadModel)(JNIEnv * env, jclass, jstring jpath, jint n_ctx, jint n_threads) { \
    return do_load_model(jstr_to_utf8(env, jpath), static_cast<int>(n_ctx), static_cast<int>(n_threads)) ? JNI_TRUE : JNI_FALSE; \
} \
EXPORT_JNI(jboolean, PKG, nativeIsLoaded)(JNIEnv *, jclass) { \
    std::lock_guard<std::mutex> lock(g_mutex); \
    return (g_model && g_ctx) ? JNI_TRUE : JNI_FALSE; \
} \
EXPORT_JNI(jstring, PKG, nativeGetModelPath)(JNIEnv * env, jclass) { \
    std::lock_guard<std::mutex> lock(g_mutex); \
    return env->NewStringUTF(g_model_path.c_str()); \
} \
EXPORT_JNI(jstring, PKG, nativeGenerate)(JNIEnv * env, jclass, jstring jsys, jstring juser, jint max_tok, jfloat temp) { \
    std::string out = do_generate(jstr_to_utf8(env, jsys), jstr_to_utf8(env, juser), \
                                  static_cast<int>(max_tok), static_cast<float>(temp)); \
    return env->NewStringUTF(out.c_str()); \
} \
EXPORT_JNI(void, PKG, nativeUnload)(JNIEnv *, jclass) { \
    std::lock_guard<std::mutex> lock(g_mutex); \
    unload_locked(); \
}

DEFINE_BINDINGS(creator)
DEFINE_BINDINGS(companion)
