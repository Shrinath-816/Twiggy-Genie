/**
 * Primary 3-pane workspace uniting Genie SSE chat (with voice, usuals, and tracking updates),
 * restaurant/menu browsing with guardrail states, and solo or group cart checkout with explicit confirmation.
 */
import React, { useEffect, useRef, useState } from "react";
import ReactMarkdown from "react-markdown";
import {
  AlertTriangle,
  ArrowLeft,
  Check,
  CheckCircle2,
  ChevronDown,
  ChevronRight,
  Clock,
  Copy,
  LogOut,
  MessageSquare,
  Mic,
  MicOff,
  Search,
  Send,
  Share2,
  ShoppingBag,
  Sparkles,
  Square,
  Star,
  Store,
  Trash2,
  User as UserIcon,
  Users,
  Utensils,
  Volume2,
} from "lucide-react";
import {
  ApiError,
  api,
  readSSE,
  type CartOut,
  type GroupCartOut,
  type MenuOut,
  type MetaResponse,
  type OrderOut,
  type OrderPreviewOut,
  type RestaurantSearchHit,
  type UserProfile,
} from "./api";
import { ThemeToggle, type ThemeMode } from "./theme";
import {
  createRecognition,
  isSpeechRecognitionSupported,
  isSpeechSynthesisSupported,
  speakText,
  stopSpeaking,
  type SpeechLang,
} from "./voice";
import {
  Badge,
  Button,
  Card,
  ConfirmDialog,
  Input,
  SpiceMeter,
  Spinner,
  Stepper,
  VegMark,
} from "./ui";

interface ToolTrace {
  name: string;
  args: Record<string, any>;
  ok?: boolean;
  summary?: string;
  ms?: number;
  by: string;
}

interface ChatMessage {
  id: string;
  role: "user" | "assistant" | "error" | "tracking";
  text: string;
  traces?: ToolTrace[];
  clarifyOptions?: string[];
  orderStatus?: string;
}

const ORDER_STAGES = [
  "PLACED",
  "ACCEPTED",
  "PREPARING",
  "OUT_FOR_DELIVERY",
  "DELIVERED",
] as const;

const WELCOME_CHIPS = [
  "Order something spicy under ₹300",
  "Show me top-rated vegetarian options",
  "I want a sweet dessert (no spice) under ₹200",
];

function formatPriceBand(band: number): string {
  return "₹".repeat(Math.max(1, Math.min(4, band)));
}

/**
 * Main authenticated workspace combining three synchronized panes:
 * - Chat: streams SSE turns from `/api/chat` with voice I/O, usuals, and tracking updates.
 * - Browse: queries `/api/restaurants` & menus directly over REST (works without an LLM).
 * - Cart / Group / Track: handles solo or shared `?group=CODE` carts, explicit confirmation
 *   previews (including the two-step >₹2,000 / budget challenge), and live order SSE.
 */
export function GenieScreen({
  user,
  meta,
  theme,
  onToggleTheme,
  initialGroupCode,
  onGroupCodeChange,
  onOpenAccount,
  onUserUpdated,
  onLogout,
}: {
  user: UserProfile;
  meta: MetaResponse | null;
  theme: ThemeMode;
  onToggleTheme: () => void;
  initialGroupCode?: string | null;
  onGroupCodeChange?: (code: string | null) => void;
  onOpenAccount: () => void;
  onUserUpdated: (updated: UserProfile) => void;
  onLogout: () => void;
}) {
  const [mobileTab, setMobileTab] = useState<"chat" | "browse" | "cart">("chat");
  const [toast, setToast] = useState<{ text: string; tone: "ok" | "err" } | null>(null);

  // Chat state
  const [sessionId, setSessionId] = useState<string | null>(null);
  const [messages, setMessages] = useState<ChatMessage[]>([]);
  const [chatInput, setChatInput] = useState("");
  const [chatBusy, setChatBusy] = useState(false);
  const [expandedTrace, setExpandedTrace] = useState<Record<string, boolean>>({});
  const chatEndRef = useRef<HTMLDivElement>(null);

  // Voice state (native Web Speech APIs, zero paid services)
  const sttSupported = isSpeechRecognitionSupported();
  const ttsSupported = isSpeechSynthesisSupported();
  const [speechLang, setSpeechLang] = useState<SpeechLang>("en-IN");
  const [listening, setListening] = useState(false);
  const [voiceError, setVoiceError] = useState<string | null>(null);
  const [speakingMsgId, setSpeakingMsgId] = useState<string | null>(null);
  const recognitionRef = useRef<ReturnType<typeof createRecognition>>(null);

  // Group cart state
  const [groupCart, setGroupCart] = useState<GroupCartOut | null>(null);
  const [groupError, setGroupError] = useState<string | null>(null);
  const [joinCodeInput, setJoinCodeInput] = useState("");
  const [copiedGroup, setCopiedGroup] = useState(false);

  // Browse state
  const [searchQuery, setSearchQuery] = useState("");
  const [cuisineFilter, setCuisineFilter] = useState("");
  const [vegOnly, setVegOnly] = useState(false);
  const [maxPrice, setMaxPrice] = useState("");
  const [spiceMin, setSpiceMin] = useState("0");
  const [spiceMax, setSpiceMax] = useState("5");
  const [openOnly, setOpenOnly] = useState(true);
  const [restaurants, setRestaurants] = useState<RestaurantSearchHit[]>([]);
  const [hiddenCount, setHiddenCount] = useState(0);
  const [browseBusy, setBrowseBusy] = useState(false);
  const [browseError, setBrowseError] = useState<string | null>(null);
  const [activeMenu, setActiveMenu] = useState<MenuOut | null>(null);
  const [menuBusy, setMenuBusy] = useState(false);

  // Cart / Preview / Order state
  const [cart, setCart] = useState<CartOut | null>(null);
  const [cartBusy, setCartBusy] = useState(false);
  const [preview, setPreview] = useState<OrderPreviewOut | null>(null);
  const [previewStale, setPreviewStale] = useState(false);
  const [confirmOpen, setConfirmOpen] = useState(false);
  const [amountChallengeTotal, setAmountChallengeTotal] = useState<number | null>(null);
  const [orderBusy, setOrderBusy] = useState(false);
  const [activeOrder, setActiveOrder] = useState<OrderOut | null>(null);
  const [replacePrompt, setReplacePrompt] = useState<{ dishId: string; msg: string } | null>(null);
  const seenTrackingKeysRef = useRef<Set<string>>(new Set());

  /** Append a deduplicated order-status card into the chat feed (keyed by `orderId:status`). */
  const postTrackingMessage = (order: OrderOut) => {
    const key = `${order.id}:${order.status}`;
    if (seenTrackingKeysRef.current.has(key)) return;
    seenTrackingKeysRef.current.add(key);

    const statusLabel = order.status.replaceAll("_", " ");
    const etaNote =
      order.status === "DELIVERED"
        ? "Enjoy your meal!"
        : order.status === "CANCELLED"
          ? "Your order was cancelled."
          : `Estimated arrival: ~${order.remaining_eta_minutes} min.`;

    setMessages((prev) => [
      ...prev,
      {
        id: `trk_${order.id}_${order.status}`,
        role: "tracking",
        orderStatus: order.status,
        text: `Order update · ${order.restaurant_name} (#${order.id.slice(0, 8)}): ${statusLabel}. ${etaNote}`,
      },
    ]);
  };

  const showToast = (text: string, tone: "ok" | "err" = "ok") => {
    setToast({ text, tone });
    window.setTimeout(() => setToast(null), 3500);
  };

  useEffect(() => {
    chatEndRef.current?.scrollIntoView({ behavior: "smooth" });
  }, [messages, chatBusy]);

  const loadCart = async () => {
    try {
      const c = await api.getCart();
      setCart(c);
    } catch {
      // Ignore on mount
    }
  };

  /** Fetch a shared group cart by code and sync `?group=CODE` into the browser URL. */
  const loadGroupCart = async (code: string) => {
    const cleaned = code.trim().toUpperCase();
    if (!cleaned) return;
    setGroupError(null);
    try {
      const g = await api.getGroupCart(cleaned);
      setGroupCart(g);
      onGroupCodeChange?.(g.share_code);
    } catch (err) {
      setGroupCart(null);
      setGroupError(err instanceof ApiError ? err.message : "Invalid or unavailable group code.");
      onGroupCodeChange?.(null);
    }
  };

  // Cleanup voice recognition and synthesis on unmount
  useEffect(() => {
    return () => {
      try {
        recognitionRef.current?.abort();
      } catch {
        // Ignore
      }
      stopSpeaking();
    };
  }, []);

  // Load initial group cart from ?group=CODE
  useEffect(() => {
    if (initialGroupCode) {
      loadGroupCart(initialGroupCode);
    }
  }, [initialGroupCode]);

  const runSearch = async () => {
    setBrowseBusy(true);
    setBrowseError(null);
    try {
      const params = new URLSearchParams();
      if (searchQuery.trim()) params.set("query", searchQuery.trim());
      if (cuisineFilter) params.set("cuisine", cuisineFilter);
      if (vegOnly) params.set("veg_only", "true");
      if (maxPrice.trim()) params.set("max_price", maxPrice.trim());
      params.set("spice_min", spiceMin);
      params.set("spice_max", spiceMax);
      params.set("open_only", openOnly ? "true" : "false");
      params.set("limit", "20");

      const res = await api.searchRestaurants(params);
      setRestaurants(res.restaurants);
      setHiddenCount(res.total_hidden_dishes);
    } catch (err) {
      setBrowseError(err instanceof ApiError ? err.message : "Failed to load restaurants");
    } finally {
      setBrowseBusy(false);
    }
  };

  useEffect(() => {
    loadCart();
    runSearch();
    api
      .listOrders()
      .then((orders) => {
        if (orders.length > 0 && orders[0].status !== "DELIVERED" && orders[0].status !== "CANCELLED") {
          setActiveOrder(orders[0]);
        }
      })
      .catch(() => {});
  }, []);

  // Open a header-authenticated SSE stream until the active order reaches a terminal state.
  // Live SSE tracking for active order (G3: posts deduplicated status updates in chat)
  useEffect(() => {
    if (!activeOrder || activeOrder.status === "DELIVERED" || activeOrder.status === "CANCELLED") {
      return;
    }
    const controller = new AbortController();
    readSSE(
      `/api/orders/${encodeURIComponent(activeOrder.id)}/events`,
      { method: "GET" },
      (ev) => {
        if (ev.event === "status" && ev.data?.id) {
          const updated = ev.data as OrderOut;
          setActiveOrder(updated);
          postTrackingMessage(updated);
        }
      },
      controller.signal
    ).catch(() => {});
    return () => controller.abort();
  }, [activeOrder?.id, activeOrder?.status]);

  const openMenu = async (restaurantId: string) => {
    setMenuBusy(true);
    try {
      const m = await api.getMenu(restaurantId);
      setActiveMenu(m);
    } catch (err) {
      showToast(err instanceof ApiError ? err.message : "Could not load menu", "err");
    } finally {
      setMenuBusy(false);
    }
  };

  /**
   * Toggle browser SpeechRecognition. Transcripts fill `chatInput` instead of
   * auto-sending so users can review/edit text and keep confirmation explicit.
   */
  const toggleListening = () => {
    setVoiceError(null);
    if (listening) {
      try {
        recognitionRef.current?.stop();
      } catch {
        // Ignore
      }
      setListening(false);
      return;
    }
    const rec = createRecognition(speechLang);
    if (!rec) {
      setVoiceError("Voice input is not supported in this browser.");
      return;
    }
    recognitionRef.current = rec;
    const baseText = chatInput.trim();
    rec.onresult = (ev: any) => {
      let transcript = "";
      for (let i = 0; i < ev.results.length; i++) {
        transcript += ev.results[i][0]?.transcript || "";
      }
      const next = [baseText, transcript.trim()].filter(Boolean).join(" ");
      setChatInput(next);
    };
    rec.onerror = (ev: any) => {
      setListening(false);
      if (ev?.error === "not-allowed" || ev?.error === "service-not-allowed") {
        setVoiceError("Microphone permission denied. Please allow mic access or type instead.");
      } else if (ev?.error && ev.error !== "aborted" && ev.error !== "no-speech") {
        setVoiceError(`Voice error: ${ev.error}`);
      }
    };
    rec.onend = () => {
      setListening(false);
    };
    try {
      setListening(true);
      rec.start();
    } catch {
      setListening(false);
      setVoiceError("Could not start microphone.");
    }
  };

  /** Toggle native SpeechSynthesis for one assistant reply (stops any prior utterance first). */
  const toggleSpeak = (msgId: string, text: string) => {
    if (speakingMsgId === msgId) {
      stopSpeaking();
      setSpeakingMsgId(null);
      return;
    }
    setSpeakingMsgId(msgId);
    const started = speakText(text, speechLang, () => setSpeakingMsgId(null));
    if (!started) setSpeakingMsgId(null);
  };

  const handleShareGroup = async () => {
    setCartBusy(true);
    try {
      const shared = await api.shareCart();
      await loadGroupCart(shared.share_code);
      showToast(`Group ready! Share code: ${shared.share_code}`);
    } catch (err) {
      showToast(err instanceof ApiError ? err.message : "Could not create group", "err");
    } finally {
      setCartBusy(false);
    }
  };

  /**
   * Add one dish to either the caller's solo cart or a joined friend's group cart.
   * For solo/owner carts, catches `DIFFERENT_RESTAURANT` to show the replace-cart dialog.
   */
  const handleAddDish = async (dishId: string, replaceCart = false) => {
    setCartBusy(true);
    try {
      if (groupCart && !groupCart.is_owner) {
        const g = await api.addGroupItem(groupCart.share_code, dishId, 1);
        setGroupCart(g);
        showToast(`Added to ${groupCart.owner_name}'s group cart`);
      } else {
        const updated = await api.addToCart(dishId, 1, replaceCart);
        setCart(updated);
        if (preview && updated.invalidated_preview) setPreviewStale(true);
        if (groupCart && groupCart.is_owner) {
          loadGroupCart(groupCart.share_code);
        }
        setReplacePrompt(null);
        showToast("Added to cart");
      }
    } catch (err) {
      if (err instanceof ApiError && err.code === "DIFFERENT_RESTAURANT" && !(groupCart && !groupCart.is_owner)) {
        setReplacePrompt({ dishId, msg: err.message });
      } else {
        showToast(err instanceof ApiError ? err.message : "Could not add dish", "err");
      }
    } finally {
      setCartBusy(false);
    }
  };

  const handleUpdateQty = async (dishId: string, qty: number) => {
    setCartBusy(true);
    try {
      if (groupCart && !groupCart.is_owner) {
        const g = await api.updateGroupItem(groupCart.share_code, dishId, qty);
        setGroupCart(g);
      } else {
        const updated = await api.updateCartItem(dishId, qty);
        setCart(updated);
        if (preview) setPreviewStale(true);
        if (groupCart && groupCart.is_owner) {
          loadGroupCart(groupCart.share_code);
        }
      }
    } catch (err) {
      showToast(err instanceof ApiError ? err.message : "Could not update cart", "err");
    } finally {
      setCartBusy(false);
    }
  };

  const handlePreview = async () => {
    setOrderBusy(true);
    try {
      const p = await api.previewOrder();
      setPreview(p);
      setPreviewStale(false);
      setAmountChallengeTotal(null);
      setConfirmOpen(true);
    } catch (err) {
      showToast(err instanceof ApiError ? err.message : "Could not preview order", "err");
    } finally {
      setOrderBusy(false);
    }
  };

  /**
   * Execute `place_order` using the preview's single-use `confirmation_id`.
   * On `AMOUNT_CONFIRMATION_REQUIRED` (>₹2,000 or above budget), keeps the dialog
   * open with `amountChallengeTotal` set so the next click passes `confirmed_total`.
   */
  const handleConfirmPlaceOrder = async () => {
    if (!preview) return;
    setOrderBusy(true);
    try {
      const placed = await api.placeOrder(
        preview.confirmation_id,
        amountChallengeTotal ?? undefined
      );
      setActiveOrder(placed);
      postTrackingMessage(placed);
      setPreview(null);
      setPreviewStale(false);
      setAmountChallengeTotal(null);
      setConfirmOpen(false);
      await loadCart();
      // Refresh profile so G2 usuals stay in sync with actual persisted orders
      api.me().then(onUserUpdated).catch(() => {});
      showToast(`Order placed at ${placed.restaurant_name}!`);
    } catch (err) {
      if (err instanceof ApiError && err.code === "AMOUNT_CONFIRMATION_REQUIRED") {
        setAmountChallengeTotal(preview.total);
        showToast(`Please confirm ₹${preview.total.toLocaleString("en-IN")} again.`, "err");
      } else {
        setConfirmOpen(false);
        showToast(err instanceof ApiError ? err.message : "Could not place order", "err");
      }
    } finally {
      setOrderBusy(false);
    }
  };

  const handleCancelOrder = async (orderId: string) => {
    setOrderBusy(true);
    try {
      const updated = await api.cancelOrder(orderId);
      setActiveOrder(updated);
      postTrackingMessage(updated);
      showToast("Order cancelled");
    } catch (err) {
      showToast(err instanceof ApiError ? err.message : "Cannot cancel order", "err");
    } finally {
      setOrderBusy(false);
    }
  };

  /**
   * Send a chat turn to `POST /api/chat` and fold streamed SSE events into UI state.
   * Events: `text`, `tool_start`/`tool_end` (trace badges), `clarify` (option chips),
   * `cart`, `preview`, `order` (triggers tracking card + refreshes usuals), `error`, `done`.
   */
  const sendChatMessage = async (text: string) => {
    const trimmed = text.trim();
    if (!trimmed || chatBusy) return;
    setChatInput("");
    setChatBusy(true);

    const userMsgId = `u_${Date.now()}`;
    const assistantMsgId = `a_${Date.now()}`;
    setMessages((prev) => [
      ...prev,
      { id: userMsgId, role: "user", text: trimmed },
      { id: assistantMsgId, role: "assistant", text: "", traces: [] },
    ]);

    try {
      await readSSE(
        "/api/chat",
        {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ message: trimmed, session_id: sessionId }),
        },
        (ev) => {
          if (ev.event === "text" && ev.data?.delta) {
            setMessages((prev) =>
              prev.map((m) =>
                m.id === assistantMsgId ? { ...m, text: m.text + ev.data.delta } : m
              )
            );
          } else if (ev.event === "tool_start") {
            setMessages((prev) =>
              prev.map((m) =>
                m.id === assistantMsgId
                  ? { ...m, traces: [...(m.traces || []), { ...ev.data }] }
                  : m
              )
            );
          } else if (ev.event === "tool_end") {
            setMessages((prev) =>
              prev.map((m) => {
                if (m.id !== assistantMsgId) return m;
                const traces = [...(m.traces || [])];
                const idx = traces.findIndex(
                  (t) => t.name === ev.data.name && t.ok === undefined
                );
                if (idx >= 0) traces[idx] = { ...traces[idx], ...ev.data };
                else traces.push(ev.data);
                return { ...m, traces };
              })
            );
          } else if (ev.event === "clarify") {
            setMessages((prev) =>
              prev.map((m) =>
                m.id === assistantMsgId
                  ? { ...m, clarifyOptions: ev.data?.options || [] }
                  : m
              )
            );
          } else if (ev.event === "cart") {
            setCart(ev.data as CartOut);
            setPreviewStale(true);
          } else if (ev.event === "preview") {
            setPreview(ev.data as OrderPreviewOut);
            setPreviewStale(false);
            setAmountChallengeTotal(null);
          } else if (ev.event === "order") {
            const ord = ev.data as OrderOut;
            setActiveOrder(ord);
            postTrackingMessage(ord);
            setPreview(null);
            setPreviewStale(false);
            setAmountChallengeTotal(null);
            loadCart();
            api.me().then(onUserUpdated).catch(() => {});
          } else if (ev.event === "error") {
            setMessages((prev) =>
              prev.map((m) =>
                m.id === assistantMsgId
                  ? { ...m, role: "error", text: ev.data?.message || "Something went wrong." }
                  : m
              )
            );
          } else if (ev.event === "done" && ev.data?.session_id) {
            setSessionId(ev.data.session_id);
          }
        }
      );
    } catch (err) {
      setMessages((prev) =>
        prev.map((m) =>
          m.id === assistantMsgId
            ? {
                ...m,
                role: "error",
                text:
                  err instanceof ApiError
                    ? err.message
                    : "Failed to connect to Genie. You can still browse and order directly.",
              }
            : m
        )
      );
    } finally {
      setChatBusy(false);
    }
  };

  return (
    <div className="flex flex-col h-screen bg-[#faf8f5] dark:bg-stone-950">
      {/* Header */}
      <header className="flex items-center justify-between border-b border-stone-200 dark:border-stone-800 bg-white dark:bg-stone-900 px-4 py-2.5 shrink-0">
        <div className="flex items-center gap-2.5">
          <div className="flex h-8 w-8 items-center justify-center rounded-xl bg-saffron-600 text-white">
            <Utensils className="h-4 w-4" />
          </div>
          <div>
            <div className="text-sm font-bold text-stone-900 dark:text-stone-100 leading-tight">Twiggy Genie</div>
            <div className="text-[11px] text-stone-500 dark:text-stone-400 leading-tight">
              {user.city} · {user.diet}
              {user.allergens.length > 0 && ` · no ${user.allergens.join(", ")}`}
            </div>
          </div>
        </div>

        <div className="flex items-center gap-1.5">
          <ThemeToggle theme={theme} onToggle={onToggleTheme} />
          <Button variant="secondary" size="sm" onClick={onOpenAccount}>
            <UserIcon className="h-3.5 w-3.5" />
            <span className="hidden sm:inline">{user.name.split(" ")[0]}</span>
          </Button>
          <Button variant="ghost" size="sm" onClick={onLogout} aria-label="Sign out">
            <LogOut className="h-3.5 w-3.5" />
            <span className="hidden sm:inline">Sign out</span>
          </Button>
        </div>
      </header>

      {/* Group Mode Banner */}
      {groupCart && (
        <div className="flex flex-wrap items-center justify-between gap-2 bg-saffron-50 dark:bg-saffron-900/30 border-b border-saffron-200 dark:border-saffron-800 px-4 py-2 text-xs text-saffron-900 dark:text-saffron-100 shrink-0">
          <div className="flex items-center gap-2">
            <Users className="h-4 w-4 text-saffron-600 dark:text-saffron-400" />
            <span>
              {groupCart.is_owner ? (
                <>
                  Group cart active — code <strong className="font-mono">{groupCart.share_code}</strong>
                </>
              ) : (
                <>
                  Adding to <strong>{groupCart.owner_name}</strong>&apos;s group cart (
                  <span className="font-mono">{groupCart.share_code}</span>)
                </>
              )}
            </span>
          </div>
          <div className="flex items-center gap-2">
            <button
              type="button"
              onClick={async () => {
                const url = `${window.location.origin}/?group=${groupCart.share_code}`;
                try {
                  await navigator.clipboard.writeText(url);
                  setCopiedGroup(true);
                  window.setTimeout(() => setCopiedGroup(false), 1800);
                } catch {
                  showToast(`Share link: ${url}`);
                }
              }}
              className="inline-flex items-center gap-1 rounded-lg border border-saffron-300 dark:border-saffron-700 bg-white dark:bg-stone-900 px-2.5 py-1 text-[11px] font-medium cursor-pointer"
            >
              {copiedGroup ? <Check className="h-3 w-3 text-emerald-600" /> : <Copy className="h-3 w-3" />}
              {copiedGroup ? "Link copied" : "Copy link"}
            </button>
            <button
              type="button"
              onClick={() => {
                setGroupCart(null);
                onGroupCodeChange?.(null);
              }}
              className="text-[11px] font-medium underline cursor-pointer"
            >
              Leave
            </button>
          </div>
        </div>
      )}

      {groupError && (
        <div className="flex items-center justify-between bg-red-50 dark:bg-red-950/50 border-b border-red-200 dark:border-red-900 px-4 py-1.5 text-xs text-red-700 dark:text-red-300 shrink-0">
          <span>{groupError}</span>
          <button type="button" onClick={() => setGroupError(null)} className="underline cursor-pointer">
            Dismiss
          </button>
        </div>
      )}

      {/* Toast */}
      {toast && (
        <div
          className={`fixed bottom-20 lg:bottom-5 left-1/2 -translate-x-1/2 z-50 rounded-xl px-4 py-2 text-xs font-medium shadow-lg ${
            toast.tone === "err" ? "bg-red-600 text-white" : "bg-stone-900 text-white"
          }`}
        >
          {toast.text}
        </div>
      )}

      {/* Main 3-Pane Desktop / Tabbed Mobile Layout */}
      <main className="flex-1 min-h-0 grid grid-cols-1 lg:grid-cols-12 gap-0 lg:gap-4 lg:p-4 max-w-[1600px] w-full mx-auto">
        {/* Pane 1: Chat */}
        <section
          className={`${
            mobileTab === "chat" ? "flex" : "hidden"
          } lg:flex lg:col-span-4 flex-col min-h-0 lg:rounded-2xl bg-white dark:bg-stone-900 lg:border lg:border-stone-200 dark:lg:border-stone-800 overflow-hidden`}
        >
          <div className="flex items-center justify-between px-4 py-3 border-b border-stone-100 dark:border-stone-800 shrink-0">
            <div className="flex items-center gap-2">
              <MessageSquare className="h-4 w-4 text-saffron-600 dark:text-saffron-400" />
              <h2 className="text-sm font-semibold text-stone-800 dark:text-stone-100">Chat with Genie</h2>
            </div>
            {(sttSupported || ttsSupported) && (
              <button
                type="button"
                onClick={() => setSpeechLang((l) => (l === "en-IN" ? "hi-IN" : "en-IN"))}
                title="Switch voice language"
                className="rounded-lg border border-stone-200 dark:border-stone-700 px-2 py-0.5 text-[10px] font-medium text-stone-600 dark:text-stone-300 cursor-pointer"
              >
                {speechLang === "en-IN" ? "EN" : "HI"}
              </button>
            )}
          </div>

          <div className="flex-1 overflow-y-auto p-4 space-y-3">
            {messages.length === 0 && (
              <div className="space-y-4 py-3">
                    <p className="text-sm text-stone-600 dark:text-stone-300">
                  Tell me what you&apos;re craving — I respect your{" "}
                  <strong>{user.diet}</strong> diet
                  {user.allergens.length > 0
                    ? ` and ${user.allergens.join(", ")} allergies`
                    : ""}
                  .
                </p>

                {/* G2: Personalized Usuals from actual persisted order history */}
                {user.usuals && user.usuals.top_dishes.length > 0 && (
                  <div className="rounded-2xl border border-saffron-200 dark:border-saffron-800 bg-saffron-50/60 dark:bg-saffron-900/20 p-3 space-y-2">
                    <div className="flex items-center gap-1.5 text-xs font-semibold text-saffron-800 dark:text-saffron-300">
                      <Sparkles className="h-3.5 w-3.5" />
                      <span>
                        Your usuals
                        {user.usuals.top_restaurant_name
                          ? ` · Top: ${user.usuals.top_restaurant_name}`
                          : ""}
                      </span>
                    </div>
                    <div className="space-y-1.5">
                      {user.usuals.top_dishes.map((dish) => (
                        <div
                          key={dish.dish_id}
                          className="flex items-center justify-between gap-2 rounded-xl bg-white dark:bg-stone-900 border border-saffron-100 dark:border-saffron-900 px-2.5 py-2 text-xs"
                        >
                          <div className="min-w-0">
                            <div className="flex items-center gap-1.5">
                              <VegMark vegType={dish.veg_type} />
                              <span className="font-medium text-stone-900 dark:text-stone-100 truncate">
                                {dish.name}
                              </span>
                            </div>
                            <p className="text-[11px] text-stone-500 truncate">
                              {dish.restaurant_name} · ₹{dish.price} · ordered {dish.order_count}×
                            </p>
                          </div>
                          {dish.is_open ? (
                            <Button
                              size="sm"
                              disabled={cartBusy}
                              onClick={() => handleAddDish(dish.dish_id)}
                            >
                              Add
                            </Button>
                          ) : (
                            <Badge tone="red">Closed</Badge>
                          )}
                        </div>
                      ))}
                    </div>
                  </div>
                )}

                <div className="flex flex-wrap gap-2">
                  {WELCOME_CHIPS.map((chip) => (
                    <button
                      key={chip}
                      type="button"
                      onClick={() => sendChatMessage(chip)}
                      className="rounded-xl border border-saffron-200 bg-saffron-50 px-3 py-1.5 text-xs font-medium text-saffron-700 hover:bg-saffron-100 transition cursor-pointer text-left"
                    >
                      {chip}
                    </button>
                  ))}
                </div>
              </div>
            )}

            {messages.map((m) => (
              <div
                key={m.id}
                className={`flex flex-col ${m.role === "user" ? "items-end" : "items-start"}`}
              >
                {m.traces && m.traces.length > 0 && (
                  <div className="mb-1.5 w-full max-w-[92%] space-y-1">
                    {m.traces.map((tr, i) => {
                      const key = `${m.id}_${i}`;
                      const isOpen = !!expandedTrace[key];
                      return (
                        <button
                          key={key}
                          type="button"
                          onClick={() =>
                            setExpandedTrace((prev) => ({ ...prev, [key]: !prev[key] }))
                          }
                          className="w-full text-left rounded-lg border border-stone-200 bg-stone-50 px-2.5 py-1 text-[11px] text-stone-600 hover:bg-stone-100 cursor-pointer"
                        >
                          <div className="flex items-center gap-1.5">
                            {isOpen ? (
                              <ChevronDown className="h-3 w-3 shrink-0" />
                            ) : (
                              <ChevronRight className="h-3 w-3 shrink-0" />
                            )}
                            <span className="font-mono font-medium">{tr.name}</span>
                            {tr.summary && <span className="truncate">· {tr.summary}</span>}
                            <span className="ml-auto shrink-0 text-stone-400">
                              {tr.ms !== undefined ? `${tr.ms}ms · ` : ""}
                              {tr.by}
                            </span>
                          </div>
                          {isOpen && (
                            <pre className="mt-1 overflow-x-auto text-[10px] text-stone-500">
                              {JSON.stringify(tr.args, null, 2)}
                            </pre>
                          )}
                        </button>
                      );
                    })}
                  </div>
                )}

                <div
                  className={`max-w-[90%] rounded-2xl px-3.5 py-2.5 text-sm ${
                    m.role === "user"
                      ? "bg-saffron-600 text-white"
                      : m.role === "error"
                        ? "bg-red-50 dark:bg-red-950/50 text-red-700 dark:text-red-300 border border-red-200 dark:border-red-900"
                        : m.role === "tracking"
                          ? `w-full max-w-full text-xs border flex items-center gap-2 ${
                              m.orderStatus === "CANCELLED"
                                ? "bg-red-50 dark:bg-red-950/50 border-red-200 dark:border-red-900 text-red-800 dark:text-red-300"
                                : m.orderStatus === "DELIVERED"
                                  ? "bg-emerald-50 dark:bg-emerald-950/50 border-emerald-200 dark:border-emerald-900 text-emerald-800 dark:text-emerald-300"
                                  : "bg-saffron-50 dark:bg-saffron-900/30 border-saffron-200 dark:border-saffron-800 text-saffron-900 dark:text-saffron-200"
                            }`
                          : "bg-stone-100 dark:bg-stone-800 text-stone-800 dark:text-stone-100 chat-markdown"
                  }`}
                >
                  {m.role === "tracking" && <CheckCircle2 className="h-3.5 w-3.5 shrink-0" />}
                  {m.role === "assistant" ? (
                    m.text ? (
                      <>
                        <ReactMarkdown>{m.text}</ReactMarkdown>
                        {ttsSupported && (
                          <button
                            type="button"
                            onClick={() => toggleSpeak(m.id, m.text)}
                            aria-label={speakingMsgId === m.id ? "Stop reading" : "Read aloud"}
                            className="mt-1.5 inline-flex items-center gap-1 text-[10px] font-medium text-stone-500 dark:text-stone-400 hover:text-saffron-600 cursor-pointer"
                          >
                            {speakingMsgId === m.id ? (
                              <>
                                <Square className="h-3 w-3" /> Stop
                              </>
                            ) : (
                              <>
                                <Volume2 className="h-3 w-3" /> Listen
                              </>
                            )}
                          </button>
                        )}
                      </>
                    ) : (
                      <Spinner label="Thinking..." />
                    )
                  ) : (
                    <span>{m.text}</span>
                  )}
                </div>

                {m.clarifyOptions && m.clarifyOptions.length > 0 && (
                  <div className="mt-1.5 flex flex-wrap gap-1.5">
                    {m.clarifyOptions.map((opt) => (
                      <button
                        key={opt}
                        type="button"
                        onClick={() => sendChatMessage(opt)}
                        className="rounded-full border border-saffron-300 bg-white px-3 py-1 text-xs font-medium text-saffron-700 hover:bg-saffron-50 cursor-pointer"
                      >
                        {opt}
                      </button>
                    ))}
                  </div>
                )}
              </div>
            ))}
            <div ref={chatEndRef} />
          </div>

          <div className="border-t border-stone-100 dark:border-stone-800 p-3 shrink-0 space-y-1.5">
            {voiceError && (
              <p className="text-[11px] text-red-600 dark:text-red-400">{voiceError}</p>
            )}
            {listening && (
              <p className="text-[11px] text-saffron-600 dark:text-saffron-400 font-medium animate-pulse">
                Listening ({speechLang})... review text before sending.
              </p>
            )}
            <form
              onSubmit={(e) => {
                e.preventDefault();
                if (listening) toggleListening();
                sendChatMessage(chatInput);
              }}
              className="flex items-center gap-2"
            >
              <Input
                value={chatInput}
                onChange={(e) => setChatInput(e.target.value)}
                placeholder="Ask Genie to find or order food..."
                disabled={chatBusy}
              />
              {sttSupported && (
                <button
                  type="button"
                  onClick={toggleListening}
                  disabled={chatBusy}
                  aria-label={listening ? "Stop listening" : "Voice input"}
                  title={listening ? "Stop listening" : "Speak to Genie"}
                  className={`inline-flex h-9 w-9 shrink-0 items-center justify-center rounded-xl border transition cursor-pointer ${
                    listening
                      ? "bg-red-600 border-red-600 text-white"
                      : "bg-white dark:bg-stone-800 border-stone-200 dark:border-stone-700 text-stone-600 dark:text-stone-300 hover:bg-stone-100 dark:hover:bg-stone-700"
                  }`}
                >
                  {listening ? <MicOff className="h-4 w-4" /> : <Mic className="h-4 w-4" />}
                </button>
              )}
              <Button type="submit" disabled={chatBusy || !chatInput.trim()} aria-label="Send message">
                <Send className="h-4 w-4" />
              </Button>
            </form>
          </div>
        </section>

        {/* Pane 2: Browse Restaurants & Menus */}
        <section
          className={`${
            mobileTab === "browse" ? "flex" : "hidden"
          } lg:flex lg:col-span-5 flex-col min-h-0 lg:rounded-2xl bg-white dark:bg-stone-900 lg:border lg:border-stone-200 dark:lg:border-stone-800 overflow-hidden`}
        >
          {activeMenu ? (
            <>
              <div className="flex items-center gap-2 px-4 py-3 border-b border-stone-100 shrink-0">
                <Button variant="ghost" size="sm" onClick={() => setActiveMenu(null)}>
                  <ArrowLeft className="h-4 w-4" /> Back
                </Button>
                <div className="min-w-0">
                  <h2 className="text-sm font-semibold text-stone-900 truncate">
                    {activeMenu.name}
                  </h2>
                  <p className="text-[11px] text-stone-500">
                    {activeMenu.cuisine} · ★ {activeMenu.rating} · {activeMenu.travel_minutes} min travel
                  </p>
                </div>
                {!activeMenu.is_open && (
                  <Badge tone="red" className="ml-auto">
                    Closed
                  </Badge>
                )}
              </div>

              <div className="flex-1 overflow-y-auto p-4 space-y-3">
                {activeMenu.injection_flagged && (
                  <div className="flex items-start gap-2 rounded-xl bg-amber-50 border border-amber-200 p-2.5 text-xs text-amber-900">
                    <AlertTriangle className="h-4 w-4 shrink-0 mt-0.5 text-amber-600" />
                    <span>
                      Untrusted text in this restaurant's description was flagged and sanitised.
                    </span>
                  </div>
                )}

                {activeMenu.description_safe && (
                  <p className="text-xs text-stone-500">{activeMenu.description_safe}</p>
                )}

                {menuBusy ? (
                  <div className="py-10 flex justify-center">
                    <Spinner label="Loading menu..." />
                  </div>
                ) : (
                  <div className="space-y-2.5">
                    {activeMenu.dishes.map((d) => (
                      <div
                        key={d.id}
                        className={`flex items-start justify-between gap-3 rounded-xl border p-3 ${
                          d.safe_for_you
                            ? "border-stone-200 dark:border-stone-700 bg-white dark:bg-stone-900"
                            : "border-stone-100 dark:border-stone-800 bg-stone-50 dark:bg-stone-800/40 opacity-65"
                        }`}
                      >
                        <div className="space-y-1 min-w-0">
                          <div className="flex items-center gap-2">
                            <VegMark vegType={d.veg_type} />
                            <span className="text-sm font-medium text-stone-900 truncate">
                              {d.name}
                            </span>
                            {d.jain_friendly && <Badge tone="green">Jain</Badge>}
                          </div>
                          <div className="flex flex-wrap items-center gap-2 text-xs text-stone-500">
                            <span className="font-semibold text-stone-800">₹{d.price}</span>
                            <SpiceMeter level={d.spice_level} />
                            <span>★ {d.rating}</span>
                            <span>{d.eta_minutes}m</span>
                          </div>
                          {d.allergens.length > 0 && (
                            <div className="flex flex-wrap gap-1">
                              {d.allergens.map((a) => (
                                <Badge key={a} tone="amber">
                                  {a.replace("_", " ")}
                                </Badge>
                              ))}
                            </div>
                          )}
                          {!d.safe_for_you && d.unsafe_reason && (
                            <p className="text-[11px] text-red-600">{d.unsafe_reason}</p>
                          )}
                        </div>
                        <Button
                          size="sm"
                          disabled={!d.safe_for_you || !activeMenu.is_open || cartBusy}
                          onClick={() => handleAddDish(d.id)}
                        >
                          Add
                        </Button>
                      </div>
                    ))}
                  </div>
                )}
              </div>
            </>
          ) : (
            <>
              <div className="p-3.5 border-b border-stone-100 space-y-2.5 shrink-0">
                <form
                  onSubmit={(e) => {
                    e.preventDefault();
                    runSearch();
                  }}
                  className="flex gap-2"
                >
                  <div className="relative flex-1">
                    <Search className="h-4 w-4 text-stone-400 absolute left-3 top-2.5" />
                    <Input
                      className="pl-9"
                      value={searchQuery}
                      onChange={(e) => setSearchQuery(e.target.value)}
                      placeholder="Search dish, cuisine, or restaurant..."
                    />
                  </div>
                  <Button type="submit" size="sm" disabled={browseBusy}>
                    Search
                  </Button>
                </form>

                <div className="flex flex-wrap items-center gap-2 text-xs">
                  <select
                    value={cuisineFilter}
                    onChange={(e) => setCuisineFilter(e.target.value)}
                    className="rounded-lg border border-stone-200 dark:border-stone-700 bg-white dark:bg-stone-800 text-stone-800 dark:text-stone-100 px-2 py-1 text-xs"
                  >
                    <option value="">All cuisines</option>
                    {(meta?.cuisines || []).map((c) => (
                      <option key={c} value={c}>
                        {c}
                      </option>
                    ))}
                  </select>

                  <label className="inline-flex items-center gap-1 rounded-lg border border-stone-200 px-2 py-1 cursor-pointer">
                    <input
                      type="checkbox"
                      checked={vegOnly}
                      onChange={(e) => setVegOnly(e.target.checked)}
                    />
                    Veg
                  </label>

                  <label className="inline-flex items-center gap-1 rounded-lg border border-stone-200 px-2 py-1 cursor-pointer">
                    <input
                      type="checkbox"
                      checked={openOnly}
                      onChange={(e) => setOpenOnly(e.target.checked)}
                    />
                    Open
                  </label>

                  <input
                    type="number"
                    min={1}
                    placeholder="Max ₹"
                    value={maxPrice}
                    onChange={(e) => setMaxPrice(e.target.value)}
                    className="w-20 rounded-lg border border-stone-200 dark:border-stone-700 bg-white dark:bg-stone-800 text-stone-800 dark:text-stone-100 px-2 py-1 text-xs"
                  />

                  <span className="inline-flex items-center gap-1 text-stone-500">
                    Spice
                    <select
                      value={spiceMin}
                      onChange={(e) => setSpiceMin(e.target.value)}
                      className="rounded border border-stone-200 dark:border-stone-700 bg-white dark:bg-stone-800 text-stone-800 dark:text-stone-100 px-1 py-0.5 text-xs"
                    >
                      {[0, 1, 2, 3, 4, 5].map((n) => (
                        <option key={n} value={n}>
                          {n}
                        </option>
                      ))}
                    </select>
                    –
                    <select
                      value={spiceMax}
                      onChange={(e) => setSpiceMax(e.target.value)}
                      className="rounded border border-stone-200 dark:border-stone-700 bg-white dark:bg-stone-800 text-stone-800 dark:text-stone-100 px-1 py-0.5 text-xs"
                    >
                      {[0, 1, 2, 3, 4, 5].map((n) => (
                        <option key={n} value={n}>
                          {n}
                        </option>
                      ))}
                    </select>
                  </span>
                </div>
              </div>

              <div className="flex-1 overflow-y-auto p-4 space-y-3">
                {hiddenCount > 0 && (
                  <p className="text-[11px] text-stone-500">
                    {hiddenCount} incompatible dishes hidden based on your profile guardrails.
                  </p>
                )}

                {browseError && (
                  <div className="rounded-xl bg-red-50 border border-red-200 p-3 text-xs text-red-700">
                    {browseError}
                  </div>
                )}

                {browseBusy ? (
                  <div className="py-12 flex justify-center">
                    <Spinner label="Searching restaurants..." />
                  </div>
                ) : restaurants.length === 0 ? (
                  <div className="py-12 text-center space-y-1">
                    <Store className="h-8 w-8 text-stone-300 mx-auto" />
                    <p className="text-sm font-medium text-stone-600">No matching restaurants</p>
                    <p className="text-xs text-stone-400">
                      Try broadening your filters or search query.
                    </p>
                  </div>
                ) : (
                  restaurants.map((r) => (
                    <Card key={r.id} className="p-3.5 space-y-2.5 hover:border-saffron-300 transition">
                      <div className="flex items-start justify-between gap-2">
                        <div className="min-w-0">
                          <div className="flex items-center gap-2">
                            <h3 className="text-sm font-semibold text-stone-900 dark:text-stone-100 truncate">
                              {r.name}
                            </h3>
                            {!r.is_open && <Badge tone="red">Closed</Badge>}
                          </div>
                          <p className="text-xs text-stone-500">
                            {r.cuisine} · {formatPriceBand(r.price_band)} · {r.open_hours}
                          </p>
                        </div>
                        <div className="flex items-center gap-1.5 shrink-0">
                          <Badge tone="green">
                            <Star className="h-3 w-3 fill-emerald-600 text-emerald-600" />
                            {r.rating}
                          </Badge>
                          {r.eta_minutes !== null && (
                            <Badge>
                              <Clock className="h-3 w-3" />
                              {r.eta_minutes}m
                            </Badge>
                          )}
                        </div>
                      </div>

                      {r.matching_dishes.length > 0 && (
                        <div className="space-y-1 border-t border-stone-100 pt-2">
                          {r.matching_dishes.slice(0, 3).map((d) => (
                            <div
                              key={d.id}
                              className="flex items-center justify-between gap-2 text-xs"
                            >
                              <div className="flex items-center gap-1.5 min-w-0">
                                <VegMark vegType={d.veg_type} />
                                <span className="truncate text-stone-700 dark:text-stone-300">{d.name}</span>
                                <SpiceMeter level={d.spice_level} />
                              </div>
                              <div className="flex items-center gap-2 shrink-0">
                                <span className="font-medium text-stone-800 dark:text-stone-100">₹{d.price}</span>
                                <button
                                  type="button"
                                  disabled={!r.is_open || cartBusy}
                                  onClick={() => handleAddDish(d.id)}
                                  className="rounded-lg bg-saffron-50 px-2 py-0.5 text-[11px] font-semibold text-saffron-700 hover:bg-saffron-100 disabled:opacity-40 cursor-pointer"
                                >
                                  + Add
                                </button>
                              </div>
                            </div>
                          ))}
                        </div>
                      )}

                      <div className="flex justify-end">
                        <Button variant="secondary" size="sm" onClick={() => openMenu(r.id)}>
                          View full menu
                        </Button>
                      </div>
                    </Card>
                  ))
                )}
              </div>
            </>
          )}
        </section>

        {/* Pane 3: Cart, Group Cart, Preview & Order Tracking */}
        <section
          className={`${
            mobileTab === "cart" ? "flex" : "hidden"
          } lg:flex lg:col-span-3 flex-col min-h-0 lg:rounded-2xl bg-white dark:bg-stone-900 lg:border lg:border-stone-200 dark:lg:border-stone-800 overflow-hidden`}
        >
          <div className="flex items-center justify-between px-4 py-3 border-b border-stone-100 dark:border-stone-800 shrink-0">
            <div className="flex items-center gap-2">
              {groupCart ? (
                <Users className="h-4 w-4 text-saffron-600 dark:text-saffron-400" />
              ) : (
                <ShoppingBag className="h-4 w-4 text-saffron-600 dark:text-saffron-400" />
              )}
              <h2 className="text-sm font-semibold text-stone-800 dark:text-stone-100">
                {groupCart ? "Group Cart" : "Cart"}{" "}
                {(groupCart ? groupCart.item_count : cart?.item_count)
                  ? `(${groupCart ? groupCart.item_count : cart?.item_count})`
                  : ""}
              </h2>
            </div>
            <div className="flex items-center gap-1">
              {!groupCart && (
                <Button variant="ghost" size="sm" onClick={handleShareGroup} title="Create group order">
                  <Share2 className="h-3.5 w-3.5" />
                </Button>
              )}
              {!groupCart && cart && cart.item_count > 0 && (
                <Button
                  variant="ghost"
                  size="sm"
                  onClick={async () => {
                    const cleared = await api.clearCart();
                    setCart(cleared);
                    setPreview(null);
                  }}
                >
                  <Trash2 className="h-3.5 w-3.5" />
                </Button>
              )}
            </div>
          </div>

          <div className="flex-1 overflow-y-auto p-4 space-y-4">
            {/* Join group box (when not in a group) */}
            {!groupCart && (
              <form
                onSubmit={(e) => {
                  e.preventDefault();
                  if (joinCodeInput.trim()) {
                    loadGroupCart(joinCodeInput.trim());
                    setJoinCodeInput("");
                  }
                }}
                className="flex gap-1.5"
              >
                <Input
                  value={joinCodeInput}
                  onChange={(e) => setJoinCodeInput(e.target.value)}
                  placeholder="Join group code..."
                  className="text-xs py-1.5"
                />
                <Button type="submit" variant="secondary" size="sm" disabled={!joinCodeInput.trim()}>
                  Join
                </Button>
              </form>
            )}

            {/* Shared Group Cart View */}
            {groupCart ? (
              <div className="space-y-3">
                <div className="text-xs font-medium text-stone-600 dark:text-stone-300">
                  {groupCart.restaurant_name || "No restaurant yet — add first dish!"}
                </div>

                {groupCart.items.length === 0 ? (
                  <p className="text-xs text-stone-400 py-4 text-center">
                    Shared cart is empty. Browse dishes to add yours!
                  </p>
                ) : (
                  <>
                    <div className="space-y-2.5">
                      {groupCart.items.map((item) => {
                        const isMine = item.added_by_user_id === user.id;
                        return (
                          <div
                            key={`${item.dish_id}-${item.added_by_user_id}`}
                            className="flex items-center justify-between gap-2 text-xs"
                          >
                            <div className="min-w-0">
                              <div className="flex items-center gap-1.5">
                                <VegMark vegType={item.veg_type} />
                                <span className="font-medium text-stone-800 dark:text-stone-100 truncate">
                                  {item.name}
                                </span>
                              </div>
                              <span className="text-[11px] text-stone-500 dark:text-stone-400">
                                by {isMine ? "You" : item.added_by_name} · ₹{item.line_total}
                              </span>
                            </div>
                            {isMine ? (
                              <Stepper
                                value={item.quantity}
                                disabled={cartBusy}
                                onChange={(q) => handleUpdateQty(item.dish_id, q)}
                              />
                            ) : (
                              <Badge>×{item.quantity}</Badge>
                            )}
                          </div>
                        );
                      })}
                    </div>

                    {/* Individual Subtotals */}
                    {groupCart.subtotals_by_user.length > 0 && (
                      <div className="rounded-xl bg-stone-50 dark:bg-stone-800/60 border border-stone-200 dark:border-stone-700 p-2.5 space-y-1 text-[11px]">
                        <div className="font-semibold text-stone-700 dark:text-stone-200">
                          Individual subtotals
                        </div>
                        {groupCart.subtotals_by_user.map((sub) => (
                          <div key={sub.user_id} className="flex justify-between text-stone-600 dark:text-stone-300">
                            <span>
                              {sub.user_id === user.id ? "You" : sub.user_name} ({sub.item_count})
                            </span>
                            <span>₹{sub.subtotal.toLocaleString("en-IN")}</span>
                          </div>
                        ))}
                      </div>
                    )}

                    <div className="border-t border-stone-100 dark:border-stone-800 pt-2.5 flex items-center justify-between text-sm font-semibold text-stone-900 dark:text-stone-100">
                      <span>Group Total</span>
                      <span>₹{groupCart.total.toLocaleString("en-IN")}</span>
                    </div>

                    {groupCart.is_owner ? (
                      <Button className="w-full" disabled={orderBusy || cartBusy} onClick={handlePreview}>
                        {orderBusy ? "Checking..." : "Preview group order"}
                      </Button>
                    ) : (
                      <p className="text-[11px] text-stone-500 dark:text-stone-400 text-center">
                        Only <strong>{groupCart.owner_name}</strong> can preview and place the final group order.
                      </p>
                    )}
                  </>
                )}
              </div>
            ) : !cart || cart.items.length === 0 ? (
              <div className="py-8 text-center space-y-1">
                <ShoppingBag className="h-8 w-8 text-stone-300 mx-auto" />
                <p className="text-sm font-medium text-stone-600">Your cart is empty</p>
                <p className="text-xs text-stone-400">
                  Add dishes from Browse or ask Genie to order.
                </p>
              </div>
            ) : (
              <div className="space-y-3">
                <div className="text-xs font-medium text-stone-600">
                  {cart.restaurant_name}
                  {cart.eta_minutes ? ` · ~${cart.eta_minutes} min` : ""}
                </div>
                {cart.items.map((item) => (
                  <div
                    key={`${item.dish_id}-${item.added_by_user_id}`}
                    className="flex items-center justify-between gap-2 text-xs"
                  >
                    <div className="min-w-0">
                      <div className="flex items-center gap-1.5">
                        <VegMark vegType={item.veg_type} />
                        <span className="font-medium text-stone-800 truncate">{item.name}</span>
                      </div>
                      <span className="text-stone-500">₹{item.line_total}</span>
                    </div>
                    <Stepper
                      value={item.quantity}
                      disabled={cartBusy}
                      onChange={(q) => handleUpdateQty(item.dish_id, q)}
                    />
                  </div>
                ))}

                <div className="border-t border-stone-100 dark:border-stone-800 pt-2.5 flex items-center justify-between text-sm font-semibold text-stone-900 dark:text-stone-100">
                  <span>Total</span>
                  <span>₹{cart.total.toLocaleString("en-IN")}</span>
                </div>

                <Button
                  className="w-full"
                  disabled={orderBusy || cartBusy}
                  onClick={handlePreview}
                >
                  {orderBusy ? "Checking..." : "Preview order"}
                </Button>
              </div>
            )}

            {/* Preview Card */}
            {preview && (
              <Card
                className={`p-3.5 space-y-2 ${
                  previewStale ? "opacity-55 border-amber-300" : "border-saffron-200 bg-saffron-50/40"
                }`}
              >
                <div className="flex items-center justify-between">
                  <span className="text-xs font-semibold text-stone-800">
                    Order Preview
                  </span>
                  <Badge tone={previewStale ? "amber" : "saffron"}>
                    {previewStale ? "Cart changed" : `₹${preview.total.toLocaleString("en-IN")}`}
                  </Badge>
                </div>
                <p className="text-[11px] text-stone-600">
                  {preview.restaurant_name} · ETA {preview.eta_minutes} min
                </p>
                {preview.needs_amount_confirmation && (
                  <p className="text-[11px] text-amber-800">
                    Requires a second confirmation (above ₹
                    {(preview.amount_challenge_threshold || 2000).toLocaleString("en-IN")}).
                  </p>
                )}
                {!previewStale && (
                  <Button
                    size="sm"
                    className="w-full"
                    disabled={orderBusy}
                    onClick={() => {
                      setAmountChallengeTotal(null);
                      setConfirmOpen(true);
                    }}
                  >
                    Confirm & Place Order
                  </Button>
                )}
              </Card>
            )}

            {/* Active Order Tracking */}
            {activeOrder && (
              <Card className="p-3.5 space-y-3 border-emerald-200">
                <div className="flex items-center justify-between gap-2">
                  <div>
                    <h3 className="text-xs font-semibold text-stone-900">
                      {activeOrder.restaurant_name}
                    </h3>
                    <p className="text-[11px] text-stone-500">
                      ₹{activeOrder.total.toLocaleString("en-IN")} ·{" "}
                      {activeOrder.status === "CANCELLED"
                        ? "Cancelled"
                        : activeOrder.status === "DELIVERED"
                          ? "Delivered"
                          : `ETA ${activeOrder.remaining_eta_minutes} min`}
                    </p>
                  </div>
                  <Badge
                    tone={
                      activeOrder.status === "CANCELLED"
                        ? "red"
                        : activeOrder.status === "DELIVERED"
                          ? "green"
                          : "saffron"
                    }
                  >
                    {activeOrder.status.replaceAll("_", " ")}
                  </Badge>
                </div>

                {activeOrder.status !== "CANCELLED" && (
                  <ol className="space-y-1.5">
                    {ORDER_STAGES.map((stage, idx) => {
                      const currentIdx = ORDER_STAGES.indexOf(
                        activeOrder.status as (typeof ORDER_STAGES)[number]
                      );
                      const done = idx <= currentIdx;
                      return (
                        <li key={stage} className="flex items-center gap-2 text-[11px]">
                          <CheckCircle2
                            className={`h-3.5 w-3.5 shrink-0 ${
                              done ? "text-emerald-600" : "text-stone-300"
                            }`}
                          />
                          <span className={done ? "text-stone-800 font-medium" : "text-stone-400"}>
                            {stage.replaceAll("_", " ")}
                          </span>
                        </li>
                      );
                    })}
                  </ol>
                )}

                {activeOrder.can_cancel && (
                  <Button
                    variant="danger"
                    size="sm"
                    className="w-full"
                    disabled={orderBusy}
                    onClick={() => handleCancelOrder(activeOrder.id)}
                  >
                    Cancel order
                  </Button>
                )}
              </Card>
            )}
          </div>
        </section>
      </main>

      {/* Mobile Tab Bar */}
      <nav className="lg:hidden grid grid-cols-3 border-t border-stone-200 dark:border-stone-800 bg-white dark:bg-stone-900 shrink-0">
        {(
          [
            { id: "chat", label: "Chat", icon: MessageSquare },
            { id: "browse", label: "Browse", icon: Store },
            {
              id: "cart",
              label: cart?.item_count ? `Cart (${cart.item_count})` : "Cart",
              icon: ShoppingBag,
            },
          ] as const
        ).map((tab) => {
          const Icon = tab.icon;
          const active = mobileTab === tab.id;
          return (
            <button
              key={tab.id}
              type="button"
              onClick={() => setMobileTab(tab.id)}
              className={`flex flex-col items-center gap-0.5 py-2 text-[11px] font-medium cursor-pointer ${
                active ? "text-saffron-600" : "text-stone-500"
              }`}
            >
              <Icon className="h-4 w-4" />
              <span>{tab.label}</span>
            </button>
          );
        })}
      </nav>

      {/* Explicit Order Confirmation Dialog (incl. ₹2,000+ second step) */}
      <ConfirmDialog
        open={confirmOpen && !!preview}
        title={
          amountChallengeTotal !== null
            ? `Re-confirm ₹${amountChallengeTotal.toLocaleString("en-IN")}`
            : "Confirm order?"
        }
        description={
          amountChallengeTotal !== null
            ? `This order of ₹${amountChallengeTotal.toLocaleString(
                "en-IN"
              )} exceeds your confirmation threshold. Please confirm again to place it.`
            : preview
              ? `Place order at ${preview.restaurant_name} for ₹${preview.total.toLocaleString(
                  "en-IN"
                )} (ETA ${preview.eta_minutes} min)?`
              : ""
        }
        confirmLabel={
          amountChallengeTotal !== null
            ? `Yes, pay ₹${amountChallengeTotal.toLocaleString("en-IN")}`
            : "Place Order"
        }
        busy={orderBusy}
        onConfirm={handleConfirmPlaceOrder}
        onCancel={() => {
          setConfirmOpen(false);
          setAmountChallengeTotal(null);
        }}
      />

      {/* Replace Cart Confirmation */}
      <ConfirmDialog
        open={!!replacePrompt}
        title="Switch restaurant?"
        description={
          replacePrompt?.msg || "Your cart has items from another restaurant. Replace it?"
        }
        confirmLabel="Replace cart"
        busy={cartBusy}
        onConfirm={() => {
          if (replacePrompt) handleAddDish(replacePrompt.dishId, true);
        }}
        onCancel={() => setReplacePrompt(null)}
      />
    </div>
  );
}
