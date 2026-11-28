(() => {
    const defaultModel = "google/gemma-4-26b-a4b-it";
    const defaultExaExcludeDomains = "facebook.com, fb.com, tiktok.com, youtube.com, youtu.be, threads.net, twitter.com, x.com, reddit.com, instagram.com, zalo.me, telegram.org, t.me, weibo.com, douyin.com, pinterest.com, linkedin.com";
    const configFieldIds = {
        model: "cfgModel",
        api_key: "cfgOpenRouterApiKey",
        exa_api_key: "cfgExaApiKey",
        exa_agent_effort: "cfgExaAgentEffort",
        exa_agent_timeout_seconds: "cfgExaAgentTimeoutSeconds",
        exa_agent_max_cost_dollars: "cfgExaAgentMaxCostDollars",
        exa_max_results: "cfgExaMaxResults",
        exa_include_domains: "cfgExaIncludeDomains",
        exa_exclude_domains: "cfgExaExcludeDomains",
        output_format_prompt: "cfgOutputFormatPrompt",
        max_prompt_words: "cfgMaxPromptWords",
        max_files: "cfgMaxFiles",
        max_url_words: "cfgMaxUrlWords"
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

    function syncModelLabels(model) {
        const modelName = String(model || defaultModel);
        const activeModel = document.getElementById("activeModelBadge");
        const heroModel = document.querySelector("[data-hero-model]");
        if (activeModel) activeModel.textContent = modelName;
        if (heroModel) heroModel.textContent = modelName;
    }

    window.loadConfig = async function loadConfig() {
        const settings = await requestConfig("/api/config");
        settings.model = settings.model || defaultModel;
        if (settings.exa_exclude_domains === undefined) {
            settings.exa_exclude_domains = defaultExaExcludeDomains;
        }
        for (const [key, id] of Object.entries(configFieldIds)) {
            const field = document.getElementById(id);
            if (field && settings[key] !== undefined && settings[key] !== null) {
                if (field.type === "checkbox") {
                    field.checked = Boolean(settings[key]);
                } else {
                    field.value = settings[key];
                }
            }
        }
        const corePrompt = document.getElementById("cfgCorePrompt");
        if (corePrompt) {
            corePrompt.value = settings.core_system_prompt || "";
        }
        syncModelLabels(settings.model);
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
                const field = getField(id);
                settings[key] = field.type === "checkbox" ? field.checked : field.value;
            }
            if (!settings.api_key.trim()) {
                throw new Error("Vui lòng cấu hình OpenRouter API Key trong Cài đặt.");
            }
            for (const key of ["max_prompt_words", "max_files", "max_url_words"]) {
                settings[key] = Number.parseInt(settings[key], 10);
                if (!Number.isFinite(settings[key]) || settings[key] < 1) {
                    throw new Error("Các giá trị giới hạn phải là số nguyên dương.");
                }
            }
            for (const key of ["exa_max_results", "exa_agent_timeout_seconds"]) {
                settings[key] = Number.parseInt(settings[key], 10);
            }
            settings.exa_agent_max_cost_dollars = Number.parseFloat(
                settings.exa_agent_max_cost_dollars
            );
            if (!Number.isFinite(settings.exa_max_results) ||
                settings.exa_max_results < 1 || settings.exa_max_results > 20) {
                throw new Error("Số kết quả Exa phải nằm trong khoảng từ 1 đến 20.");
            }
            if (!Number.isFinite(settings.exa_agent_timeout_seconds) ||
                settings.exa_agent_timeout_seconds < 15 ||
                settings.exa_agent_timeout_seconds > 900) {
                throw new Error("Thời gian chờ Exa Agent phải nằm trong khoảng từ 15 đến 900 giây.");
            }
            if (!Number.isFinite(settings.exa_agent_max_cost_dollars) ||
                settings.exa_agent_max_cost_dollars < 1 ||
                settings.exa_agent_max_cost_dollars > 100) {
                throw new Error("Trần chi phí Exa Agent phải nằm trong khoảng từ 1 đến 100 USD.");
            }

            await requestConfig("/api/config", {
                method: "POST",
                headers: { "Content-Type": "application/json" },
                body: JSON.stringify(settings)
            });
            syncModelLabels(settings.model);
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
