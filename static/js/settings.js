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
        max_url_words: "cfgMaxUrlWords",
        max_file_words: "cfgMaxFileWords"
    };
    let latestConfigSettings = {};
    const maxFileCharsPerWord = 6;
    const markdownTags = new Set([
        "A", "BLOCKQUOTE", "BR", "CODE", "DEL", "EM", "H1", "H2", "H3",
        "H4", "H5", "H6", "HR", "LI", "OL", "P", "PRE", "S", "STRONG",
        "TABLE", "TBODY", "TD", "TH", "THEAD", "TR", "UL"
    ]);

    function sanitizeMarkdownHtml(markdown) {
        const source = window.marked?.parse
            ? window.marked.parse(String(markdown || ""))
            : String(markdown || "").replace(/[&<>"]/g, character => ({
                "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;"
            })[character]);
        const document = new DOMParser().parseFromString(source, "text/html");
        const sanitizeChildren = parent => {
            for (const node of Array.from(parent.childNodes)) {
                if (node.nodeType !== Node.ELEMENT_NODE) continue;
                if (!markdownTags.has(node.tagName)) {
                    node.replaceWith(document.createTextNode(node.textContent || ""));
                    continue;
                }
                for (const attribute of Array.from(node.attributes)) {
                    if (node.tagName !== "A" || !["href", "title"].includes(attribute.name.toLowerCase())) {
                        node.removeAttribute(attribute.name);
                    }
                }
                if (node.tagName === "A") {
                    const href = node.getAttribute("href") || "";
                    if (!/^(https?:|mailto:)/i.test(href)) {
                        node.removeAttribute("href");
                    } else {
                        node.setAttribute("rel", "noopener noreferrer");
                    }
                }
                sanitizeChildren(node);
            }
        };
        sanitizeChildren(document.body);
        return document.body.innerHTML;
    }

    function renderPromptPreview(preview, markdown) {
        if (preview) preview.innerHTML = sanitizeMarkdownHtml(markdown);
    }

    function setOutputFormatMode(editing) {
        const editor = document.getElementById("cfgOutputFormatPrompt");
        const preview = document.getElementById("cfgOutputFormatPreview");
        const previewTab = document.getElementById("cfgOutputPreviewTab");
        const editTab = document.getElementById("cfgOutputEditTab");
        if (!editor || !preview || !previewTab || !editTab) return;
        editor.hidden = !editing;
        editor.style.display = editing ? "block" : "none";
        preview.hidden = editing;
        preview.style.display = editing ? "none" : "block";
        previewTab.classList.toggle("active", !editing);
        previewTab.setAttribute("aria-selected", String(!editing));
        editTab.classList.toggle("active", editing);
        editTab.setAttribute("aria-selected", String(editing));
        if (!editing) renderPromptPreview(preview, editor.value);
    }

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

    function updateMaxFileWordsHint(value) {
        const hint = document.getElementById("cfgMaxFileWordsChars");
        if (!hint) return;
        const words = Number.parseInt(
            value ?? document.getElementById("cfgMaxFileWords")?.value,
            10
        );
        hint.textContent = Number.isFinite(words) && words > 0
            ? `≈ ${new Intl.NumberFormat("vi-VN").format(words * maxFileCharsPerWord)} ký tự (ước tính)`
            : `1 từ ≈ ${maxFileCharsPerWord} ký tự`;
    }

    function renderTrialKeyStatus(settings) {
        const remaining = Number(settings.trial_remaining ?? 0);
        const maximum = Number(settings.trial_max_uses ?? 2);
        const personalKeyStatus = keyConfigured => {
            if (keyConfigured) return "Đã cấu hình key cá nhân.";
            if (settings.system_trial_available) {
                return `Đang dùng key dùng thử mặc định · còn ${remaining}/${maximum} lượt.`;
            }
            return "Chưa cấu hình key cá nhân; key dùng thử mặc định hiện chưa khả dụng.";
        };
        const openRouterStatus = document.getElementById("cfgOpenRouterTrialStatus");
        const exaStatus = document.getElementById("cfgExaTrialStatus");
        if (openRouterStatus) {
            openRouterStatus.textContent = personalKeyStatus(
                Boolean(settings.has_user_openrouter_key)
            );
        }
        if (exaStatus) {
            exaStatus.textContent = personalKeyStatus(
                Boolean(settings.has_user_exa_key)
            );
        }
    }

    window.loadConfig = async function loadConfig() {
        const settings = await requestConfig("/api/config");
        latestConfigSettings = settings;
        window.syncClientLimits?.(settings);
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
            renderPromptPreview(corePrompt, settings.core_system_prompt || "");
        }
        renderPromptPreview(
            document.getElementById("cfgOutputFormatPreview"),
            settings.output_format_prompt || ""
        );
        setOutputFormatMode(false);
        syncModelLabels(settings.model);
        renderTrialKeyStatus(settings);
        updateMaxFileWordsHint(settings.max_file_words);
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
            if (!settings.api_key.trim() && !latestConfigSettings.system_trial_available) {
                throw new Error("Vui lòng cấu hình OpenRouter API Key trong Cài đặt.");
            }
            for (const key of ["max_prompt_words", "max_files", "max_url_words"]) {
                settings[key] = Number.parseInt(settings[key], 10);
                if (!Number.isFinite(settings[key]) || settings[key] < 1) {
                    throw new Error("Các giá trị giới hạn phải là số nguyên dương.");
                }
            }
            settings.max_file_words = Number.parseInt(settings.max_file_words, 10);
            if (!Number.isFinite(settings.max_file_words) ||
                settings.max_file_words < 500 || settings.max_file_words > 200000) {
                throw new Error("Giới hạn từ tệp phải nằm trong khoảng 500 đến 200.000.");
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
            window.syncClientLimits?.(settings);
            renderPromptPreview(
                document.getElementById("cfgOutputFormatPreview"),
                settings.output_format_prompt
            );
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

    document.addEventListener("DOMContentLoaded", () => {
        document.getElementById("cfgOutputPreviewTab")?.addEventListener(
            "click", () => setOutputFormatMode(false)
        );
        document.getElementById("cfgOutputEditTab")?.addEventListener(
            "click", () => setOutputFormatMode(true)
        );
        document.getElementById("cfgOutputFormatPrompt")?.addEventListener(
            "input",
            event => renderPromptPreview(
                document.getElementById("cfgOutputFormatPreview"),
                event.currentTarget.value
            )
        );
        document.getElementById("cfgMaxFileWords")?.addEventListener(
            "input",
            event => updateMaxFileWordsHint(event.currentTarget.value)
        );
        updateMaxFileWordsHint();
    });
})();
