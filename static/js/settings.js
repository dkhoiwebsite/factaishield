(() => {
    const configFieldIds = {
        model: "cfgModel",
        api_key: "cfgApiKey",
        system_prompt: "cfgPrompt",
        max_prompt_words: "cfgMaxPromptWords",
        max_files: "cfgMaxFiles",
        max_url_words: "cfgMaxUrlWords",
        max_audio_words: "cfgMaxAudioWords",
        audio_transcription_language: "cfgAudioLanguage"
    };

    function getField(id) {
        const field = document.getElementById(id);
        if (!field) {
            throw new Error(`Không tìm thấy trường cấu hình: ${id}`);
        }
        return field;
    }

    async function requestConfig(url, options = {}) {
        const response = await fetch(url, {
            credentials: "same-origin",
            cache: "no-store",
            ...options
        });
        const result = await response.json();
        if (!response.ok) {
            throw new Error(result.detail || result.message || `Yêu cầu thất bại (${response.status}).`);
        }
        return result;
    }

    function showSettingsError(error) {
        alert(`Không thể xử lý cấu hình: ${error.message}`);
    }

    window.loadConfig = async function loadConfig() {
        const settings = await requestConfig("/api/config");
        for (const [key, id] of Object.entries(configFieldIds)) {
            const field = document.getElementById(id);
            if (field && settings[key] !== undefined && settings[key] !== null) {
                field.value = settings[key];
            }
        }
        return settings;
    };

    window.openSettings = function openSettings() {
        const modal = document.getElementById("settingsModal");
        if (!modal) {
            showSettingsError(new Error("Không tìm thấy cửa sổ cấu hình."));
            return;
        }
        modal.style.display = "flex";
        window.loadConfig().catch(showSettingsError);
    };

    window.saveSettings = async function saveSettings() {
        const button = document.getElementById("btnSaveSettings");
        const originalLabel = button?.textContent;
        if (button) {
            button.disabled = true;
            button.textContent = "Đang lưu...";
        }

        try {
            const settings = {};
            for (const [key, id] of Object.entries(configFieldIds)) {
                settings[key] = getField(id).value;
            }
            for (const key of ["max_prompt_words", "max_files", "max_url_words", "max_audio_words"]) {
                settings[key] = Number.parseInt(settings[key], 10);
                if (!Number.isFinite(settings[key]) || settings[key] < 1) {
                    throw new Error("Các giá trị giới hạn phải là số nguyên dương.");
                }
            }

            await requestConfig("/api/config", {
                method: "POST",
                headers: { "Content-Type": "application/json" },
                body: JSON.stringify(settings)
            });
            const activeModel = document.getElementById("activeModelBadge");
            if (activeModel) {
                activeModel.textContent = settings.model;
            }
            window.closeSettings();
            if (typeof window.showToast === "function") {
                window.showToast("Đã lưu cấu hình.", "success");
            }
        } catch (error) {
            showSettingsError(error);
        } finally {
            if (button) {
                button.disabled = false;
                button.textContent = originalLabel || "Lưu Cấu Hình";
            }
        }
    };

    window.confirmResetSettings = async function confirmResetSettings() {
        if (!confirm("Bạn có chắc muốn khôi phục cấu hình mặc định?")) {
            return;
        }

        const button = document.getElementById("btnResetSettings");
        const originalLabel = button?.textContent;
        if (button) {
            button.disabled = true;
            button.textContent = "Đang khôi phục...";
        }

        try {
            await requestConfig("/api/config/reset", { method: "POST" });
            await window.loadConfig();
            if (typeof window.showToast === "function") {
                window.showToast("Đã khôi phục cấu hình mặc định.", "success");
            }
        } catch (error) {
            showSettingsError(error);
        } finally {
            if (button) {
                button.disabled = false;
                button.textContent = originalLabel || "Khôi phục mặc định gốc";
            }
        }
    };
})();
