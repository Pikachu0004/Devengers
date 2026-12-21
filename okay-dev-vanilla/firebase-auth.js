/**
 * Devengers Firebase Social Auth Helper (Google & GitHub).
 * Uses Firebase Auth JS Compat SDK (CDN) + Devengers /api/auth/firebase verification.
 */
(function () {
    const DEFAULT_FIREBASE_CONFIG = {
        apiKey: "AIzaSyCF8nhoxIHuAnlT26pdEtWXaAijJAVtP0I",
        authDomain: "www.devengers.org",
        projectId: "devengersbykishan",
        storageBucket: "devengersbykishan.firebasestorage.app",
        messagingSenderId: "301409068754",
        appId: "1:301409068754:web:578c3c129ef88e8c742f0b",
        measurementId: "G-MBTYFFXLW1"
    };

    const SOCIAL_PROVIDERS = [
        {
            key: "google",
            label: "Continue with Google",
            icon: `<svg class="w-5 h-5 shrink-0" viewBox="0 0 24 24" aria-hidden="true">
                <path fill="#4285F4" d="M23.745 12.27c0-.7-.06-1.4-.19-2.07H12v4.51h6.6c-.29 1.52-1.14 2.82-2.4 3.68v3.05h3.88c2.27-2.09 3.665-5.17 3.665-9.17z"/>
                <path fill="#34A853" d="M12 24c3.24 0 5.95-1.08 7.93-2.91l-3.88-3.05c-1.08.72-2.45 1.16-4.05 1.16-3.12 0-5.77-2.11-6.72-4.96H1.29v3.14C3.26 21.3 7.31 24 12 24z"/>
                <path fill="#FBBC05" d="M5.28 14.24c-.24-.72-.38-1.49-.38-2.24s.14-1.52.38-2.24V6.62H1.29C.47 8.24 0 10.06 0 12s.47 3.76 1.29 5.38l3.99-3.14z"/>
                <path fill="#EA4335" d="M12 4.75c1.77 0 3.35.61 4.6 1.8l3.42-3.42C17.95 1.19 15.24 0 12 0 7.31 0 3.26 2.7 1.29 6.62l3.99 3.14c.95-2.85 3.6-4.96 6.72-4.96z"/>
            </svg>`
        },
        {
            key: "github",
            label: "Continue with GitHub",
            icon: `<svg class="w-5 h-5 shrink-0 fill-current text-white" viewBox="0 0 24 24" aria-hidden="true">
                <path fill-rule="evenodd" clip-rule="evenodd" d="M12 0C5.37 0 0 5.37 0 12c0 5.31 3.435 9.795 8.205 11.385.6.105.825-.255.825-.57 0-.285-.015-1.23-.015-2.235-3.015.555-3.795-.735-4.035-1.41-.135-.345-.72-1.41-1.23-1.695-.42-.225-1.02-.78-.015-.795.945-.015 1.62.87 1.845 1.23 1.08 1.815 2.805 1.305 3.495.99.105-.78.42-1.305.765-1.605-2.67-.3-5.46-1.335-5.46-5.925 0-1.305.465-2.385 1.23-3.225-.12-.3-.54-1.53.12-3.18 0 0 1.005-.315 3.3 1.23.96-.27 1.98-.405 3-.405s2.04.135 3 .405c2.295-1.56 3.3-1.23 3.3-1.23.66 1.65.24 2.88.12 3.18.765.84 1.23 1.905 1.23 3.225 0 4.605-2.805 5.625-5.475 5.925.435.375.81 1.095.81 2.22 0 1.605-.015 2.895-.015 3.3 0 .315.225.69.825.57A12.02 12.02 0 0024 12c0-6.63-5.37-12-12-12z"/>
            </svg>`
        }
    ];

    const PROVIDER_LABELS = SOCIAL_PROVIDERS.reduce((acc, item) => {
        acc[item.key] = item.key.charAt(0).toUpperCase() + item.key.slice(1);
        return acc;
    }, {});

    let firebaseReady = false;
    let initPromise = null;

    async function ensureFirebaseInitialized() {
        if (firebaseReady && window.firebase && firebase.apps && firebase.apps.length > 0) {
            return true;
        }
        if (initPromise) return initPromise;

        initPromise = (async () => {
            if (!window.firebase || typeof window.firebase.initializeApp !== "function") {
                throw new Error("Firebase SDK failed to load. Please refresh the page.");
            }
            let cfg = Object.assign({}, DEFAULT_FIREBASE_CONFIG, window.DEVENGERS_FIREBASE_CONFIG || {});
            try {
                const res = await fetch("/api/auth/firebase/config");
                if (res.ok) {
                    const remoteCfg = await res.json();
                    if (remoteCfg && remoteCfg.apiKey && remoteCfg.projectId) {
                        cfg = Object.assign({}, cfg, remoteCfg);
                    }
                }
            } catch (e) {
                // Fallback to built-in config
            }

            if (window.location.hostname === "localhost" || window.location.hostname === "127.0.0.1") {
                cfg.authDomain = "devengersbykishan.firebaseapp.com";
            }

            if (!firebase.apps.length) {
                firebase.initializeApp(cfg);
            }
            firebaseReady = true;
            return true;
        })();

        try {
            return await initPromise;
        } finally {
            initPromise = null;
        }
    }

    function createProvider(providerKey) {
        switch (providerKey) {
            case "google": {
                const p = new firebase.auth.GoogleAuthProvider();
                p.addScope("email");
                p.addScope("profile");
                p.setCustomParameters({ prompt: "select_account" });
                return p;
            }
            case "github": {
                const p = new firebase.auth.GithubAuthProvider();
                p.addScope("user:email");
                p.addScope("read:user");
                return p;
            }
            default:
                throw new Error("Unsupported sign-in provider: " + providerKey);
        }
    }

    function formatFirebaseError(err, providerKey) {
        const label = PROVIDER_LABELS[providerKey] || "Social";
        const code = (err && err.code) || "";
        if (code === "auth/popup-closed-by-user" || code === "auth/cancelled-popup-request") {
            return `${label} sign-in popup was closed before completing.`;
        }
        if (code === "auth/operation-not-allowed") {
            return `${label} sign-in is not enabled yet in Firebase Console. Enable ${label} under Authentication → Sign-in method, or use Google / Email.`;
        }
        if (code === "auth/account-exists-with-different-credential") {
            return "An account already exists with this email using a different sign-in method (e.g. Google or Email). Sign in with that method first, or enable email account linking in Firebase Console.";
        }
        if (code === "auth/unauthorized-domain") {
            return `This domain (${window.location.hostname}) is not authorized in Firebase Console → Authentication → Settings → Authorized domains.`;
        }
        if (code === "auth/network-request-failed") {
            return "Network error reaching Firebase Auth. Please check your internet connection.";
        }
        return (err && err.message) || `${label} sign-in failed. Please try again.`;
    }

    async function exchangeFirebaseUser(fbUser, extraInfo, providerKey, otp) {
        const idToken = await fbUser.getIdToken(true);
        const githubHandle =
            providerKey === "github" && extraInfo && extraInfo.username
                ? extraInfo.username
                : "";

        const res = await fetch("/api/auth/firebase", {
            method: "POST",
            headers: { "Content-Type": "application/json" },
            body: JSON.stringify({
                idToken,
                provider: providerKey || "firebase",
                github_handle: githubHandle,
                otp: otp || null
            })
        });

        const data = await res.json();
        if (data && data.requires_otp) {
            return {
                requires_otp: true,
                idToken,
                email: data.email,
                message: data.message,
                dev_otp: data.dev_otp,
                provider: providerKey
            };
        }

        if (res.ok && data.success) {
            if (data.token) {
                try { localStorage.setItem("devengers_token", data.token); } catch (e) {}
            }
            if (data.user) {
                if (data.redirect) data.user._redirect = data.redirect;
                try {
                    localStorage.setItem("devengers_user_session", JSON.stringify(data.user));
                    localStorage.setItem("devengers_avatar_cache", JSON.stringify({
                        id: data.user.id || "",
                        email: data.user.email || "",
                        name: data.user.name || "",
                        avatar_url: (data.user.avatar_url && data.user.avatar_url.length < 48000) ? data.user.avatar_url : ""
                    }));
                } catch (e) {}
                try {
                    if (window.DevengersAuth) {
                        window.DevengersAuth.currentUser = data.user;
                        if (typeof window.DevengersAuth.cacheNavbarAvatarThumbnail === "function") {
                            window.DevengersAuth.cacheNavbarAvatarThumbnail(data.user.avatar_url || "");
                        }
                        if (typeof window.DevengersAuth.updateNavbar === "function") {
                            window.DevengersAuth.updateNavbar(data.user);
                        }
                    }
                    if (window.DevengersNotifications && window.DevengersNotifications.resetOwnerConnectOnLogin) {
                        window.DevengersNotifications.resetOwnerConnectOnLogin();
                    }
                    if (typeof window.DevengersTrack === "function") {
                        window.DevengersTrack(data.is_new_user ? "sign_up" : "login", {
                            method: providerKey || "google"
                        });
                    }
                } catch (_) {}
            }
            return {
                success: true,
                user: data.user,
                token: data.token,
                redirect: data.redirect || "/profile"
            };
        }

        return {
            success: false,
            error: (data && data.error) || "Server rejected social authentication."
        };
    }

    window.DevengersFirebaseAuth = {
        async signIn(providerKey, otp) {
            let authModeNotice = "";
            const isStandaloneOrMobile = (
                window.matchMedia && window.matchMedia("(display-mode: standalone)").matches
            ) || window.navigator.standalone === true;

            try {
                await ensureFirebaseInitialized();
                const provider = createProvider(providerKey);

                // Standalone PWAs frequently kill external OAuth popups before postMessage completes; use redirect directly.
                if (isStandaloneOrMobile) {
                    sessionStorage.setItem("devengers_pending_fb_provider", providerKey);
                    await firebase.auth().signInWithRedirect(provider);
                    return { redirected: true };
                }

                const popupOpenedAt = Date.now();
                try {
                    const result = await firebase.auth().signInWithPopup(provider);
                    const extraInfo = result.additionalUserInfo || {};
                    if (!result.user) {
                        return { success: false, error: "No user account returned by provider." };
                    }
                    return await exchangeFirebaseUser(result.user, extraInfo, providerKey, otp);
                } catch (err) {
                    const elapsedMs = Date.now() - popupOpenedAt;
                    const code = (err && err.code) || "";
                    const autoClosedQuickly = (code === "auth/popup-closed-by-user" || code === "auth/cancelled-popup-request") && elapsedMs < 4500;
                    const shouldRedirectFallback =
                        code === "auth/popup-blocked" ||
                        code === "auth/operation-not-supported-in-this-environment" ||
                        code === "auth/web-storage-unsupported" ||
                        autoClosedQuickly;

                    if (shouldRedirectFallback) {
                        try {
                            sessionStorage.setItem("devengers_pending_fb_provider", providerKey);
                            await firebase.auth().signInWithRedirect(provider);
                            return { redirected: true };
                        } catch (redirErr) {
                            return { success: false, error: formatFirebaseError(redirErr, providerKey) };
                        }
                    }

                    // If popup closed later because Chrome third-party / COOP dropped opener, retry automatically via redirect once per click flow
                    if (code === "auth/popup-closed-by-user") {
                        const alreadyRetried = sessionStorage.getItem("devengers_fb_redir_retry") === "1";
                        if (!alreadyRetried) {
                            try {
                                sessionStorage.setItem("devengers_fb_redir_retry", "1");
                                sessionStorage.setItem("devengers_pending_fb_provider", providerKey);
                                await firebase.auth().signInWithRedirect(provider);
                                return { redirected: true };
                            } catch (_) {}
                        }
                        sessionStorage.removeItem("devengers_fb_redir_retry");
                        authModeNotice = "Popup closed before sign-in finished. Please allow popups or try again.";
                    }
                    return { success: false, error: authModeNotice || formatFirebaseError(err, providerKey) };
                }
            } catch (outerErr) {
                return { success: false, error: formatFirebaseError(outerErr, providerKey) };
            }
        },

        async verifyPendingAdminToken(idToken, providerKey, otp) {
            try {
                const res = await fetch("/api/auth/firebase", {
                    method: "POST",
                    headers: { "Content-Type": "application/json" },
                    body: JSON.stringify({ idToken, provider: providerKey || "firebase", otp })
                });
                const data = await res.json();
                if (res.ok && data.success) {
                    if (data.token) {
                        try { localStorage.setItem("devengers_token", data.token); } catch (e) {}
                    }
                    if (data.user) {
                        if (data.redirect) data.user._redirect = data.redirect;
                        try {
                            localStorage.setItem("devengers_user_session", JSON.stringify(data.user));
                            localStorage.setItem("devengers_avatar_cache", JSON.stringify({
                                id: data.user.id || "",
                                email: data.user.email || "",
                                name: data.user.name || "",
                                avatar_url: (data.user.avatar_url && data.user.avatar_url.length < 48000) ? data.user.avatar_url : ""
                            }));
                        } catch (e) {}
                        if (window.DevengersAuth) {
                            window.DevengersAuth.currentUser = data.user;
                            if (typeof window.DevengersAuth.cacheNavbarAvatarThumbnail === "function") {
                                window.DevengersAuth.cacheNavbarAvatarThumbnail(data.user.avatar_url || "");
                            }
                            if (typeof window.DevengersAuth.updateNavbar === "function") {
                                window.DevengersAuth.updateNavbar(data.user);
                            }
                        }
                    }
                    if (window.DevengersNotifications && window.DevengersNotifications.resetOwnerConnectOnLogin) {
                        window.DevengersNotifications.resetOwnerConnectOnLogin();
                    }
                    return { success: true, user: data.user, redirect: data.redirect || "/profile" };
                }
                return { success: false, error: (data && data.error) || "Invalid Admin 2FA OTP." };
            } catch (e) {
                return { success: false, error: "Network connection failed." };
            }
        },

        async checkRedirectResult() {
            try {
                await ensureFirebaseInitialized();
                const result = await firebase.auth().getRedirectResult();
                const pendingProvider = sessionStorage.getItem("devengers_pending_fb_provider") || "";
                if (result && result.user) {
                    const providerKey = pendingProvider || "firebase";
                    sessionStorage.removeItem("devengers_pending_fb_provider");
                    sessionStorage.removeItem("devengers_fb_redir_retry");
                    return await exchangeFirebaseUser(result.user, result.additionalUserInfo || {}, providerKey);
                }
                // Mobile browser fallback: if getRedirectResult returned null due to storage partitioning
                // but Firebase already has the authenticated currentUser after redirect, complete sign-in!
                if (pendingProvider && firebase.auth().currentUser) {
                    sessionStorage.removeItem("devengers_pending_fb_provider");
                    sessionStorage.removeItem("devengers_fb_redir_retry");
                    return await exchangeFirebaseUser(firebase.auth().currentUser, {}, pendingProvider);
                }
            } catch (err) {
                const providerKey = sessionStorage.getItem("devengers_pending_fb_provider") || "firebase";
                sessionStorage.removeItem("devengers_pending_fb_provider");
                sessionStorage.removeItem("devengers_fb_redir_retry");
                if (err && err.code) {
                    return { success: false, error: formatFirebaseError(err, providerKey) };
                }
            }
            return null;
        },

        getRedirectDestination(user, explicitRedirect) {
            const urlParams = new URLSearchParams(window.location.search);
            let redirectParam = urlParams.get("redirect");
            if (!redirectParam) {
                try { redirectParam = sessionStorage.getItem("devengers_auth_redirect"); } catch (e) {}
            }
            if (redirectParam && !redirectParam.startsWith("http") && !redirectParam.startsWith("//")) {
                try { sessionStorage.removeItem("devengers_auth_redirect"); } catch (e) {}
                return redirectParam;
            }
            const srvDest = explicitRedirect || (user && user._redirect) || "";
            if (srvDest && !srvDest.startsWith("http") && !srvDest.startsWith("//")) {
                return srvDest;
            }
            return "/profile";
        },

        mountButtons(containerId, hooks = {}) {
            const mountEl = document.getElementById(containerId);
            if (!mountEl) return;

            const dividerLabel = mountEl.getAttribute("data-divider-label") || "OR CONTINUE WITH EMAIL";
            const btnsHtml = SOCIAL_PROVIDERS.map(p => `
                <button type="button" data-firebase-provider="${p.key}"
                    class="firebase-social-btn w-full flex items-center justify-center gap-3 bg-[#141418] hover:bg-[#1e1e26] border-2 border-zinc-700 hover:border-[#CDFF29] text-white font-mono font-bold text-xs uppercase tracking-wider px-4 py-3 rounded-xl transition-all shadow-[2px_2px_0px_0px_rgba(0,0,0,1)] cursor-pointer disabled:opacity-50 disabled:cursor-wait">
                    ${p.icon}
                    <span class="firebase-btn-label">${p.label}</span>
                </button>
            `).join("");

            mountEl.innerHTML = `
                <div class="w-full flex flex-col gap-2.5">${btnsHtml}</div>
                <div class="w-full flex items-center gap-3 my-5">
                    <div class="flex-1 h-px bg-zinc-800"></div>
                    <span class="text-[10px] font-mono tracking-widest text-gray-500 uppercase">${dividerLabel}</span>
                    <div class="flex-1 h-px bg-zinc-800"></div>
                </div>
            `;

            const buttons = mountEl.querySelectorAll(".firebase-social-btn");
            const setBusy = (activeBtn, busyText) => {
                buttons.forEach(b => {
                    b.disabled = Boolean(activeBtn);
                    const lbl = b.querySelector(".firebase-btn-label");
                    const p = SOCIAL_PROVIDERS.find(item => item.key === b.dataset.firebaseProvider);
                    if (lbl && p) {
                        lbl.textContent = (activeBtn === b && busyText) ? busyText : p.label;
                    }
                });
            };

            const handleAuthOutcome = (res) => {
                if (!res || res.redirected) return;
                if (res.requires_otp && typeof hooks.onRequiresOtp === "function") {
                    setBusy(null);
                    hooks.onRequiresOtp(res);
                    return;
                }
                if (res.success) {
                    if (typeof hooks.onSuccess === "function") {
                        hooks.onSuccess(res);
                    } else {
                        window.location.href = this.getRedirectDestination(res.user);
                    }
                    return;
                }
                setBusy(null);
                if (typeof hooks.onError === "function") {
                    hooks.onError(res.error || "Authentication failed.");
                }
            };

            buttons.forEach(btn => {
                btn.addEventListener("click", async () => {
                    const providerKey = btn.dataset.firebaseProvider;
                    const label = PROVIDER_LABELS[providerKey] || "Provider";
                    if (typeof hooks.onClearMessages === "function") hooks.onClearMessages();
                    setBusy(btn, `Connecting to ${label}...`);
                    const res = await this.signIn(providerKey);
                    handleAuthOutcome(res);
                });
            });

            // Handle redirect flow completion (when browser blocked popup)
            this.checkRedirectResult().then(res => {
                if (res) handleAuthOutcome(res);
            });
        }
    };
})();
