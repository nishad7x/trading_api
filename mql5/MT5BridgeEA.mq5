//+------------------------------------------------------------------+
//| MT5BridgeEA.mq5                                                  |
//| AlgoTrade bridge: lets a localhost Python backend read data from |
//| this terminal and (only when explicitly allowed) submit orders.  |
//|                                                                  |
//| The EA is the HTTP *client*. Every PollMs it POSTs a heartbeat to |
//| <BridgeUrl>/bridge/v1/poll, receives queued commands (one per    |
//| line: id<TAB>type<TAB>k=v&k=v), executes them and POSTs each     |
//| result as JSON to <BridgeUrl>/bridge/v1/result.                  |
//|                                                                  |
//| Setup: Tools > Options > Expert Advisors >                       |
//|   [x] Allow WebRequest for listed URL: http://127.0.0.1:8799     |
//|                                                                  |
//| Safety gates enforced HERE, independently of Python:             |
//|   * AllowTrading=false by default -> order_send always refused   |
//|   * AllowRealAccount=false -> order_send refused unless the       |
//|     account reports ACCOUNT_TRADE_MODE_DEMO                       |
//|   * orders/modifications only for magic numbers in               |
//|     [MagicMin, MagicMax]; manual trades and other EAs untouched  |
//| Educational/research software. Not financial advice.            |
//+------------------------------------------------------------------+
#property copyright "AlgoTrade (built on awesome-claude-trading)"
#property version   "1.10"
#property strict

#define EA_VERSION       "0.2.0"
#define PROTOCOL_VERSION 1
#define MAX_TICK_ROWS    100000

input string BridgeUrl        = "http://127.0.0.1:8799"; // Bridge URL (must be in the WebRequest allow-list)
input string BridgeToken      = "";                      // Same value as BRIDGE_TOKEN in your .env (>= 32 chars)
input int    PollMs           = 250;                     // Poll interval, ms
input int    HttpTimeoutMs    = 3000;                    // WebRequest timeout, ms
input bool   AllowTrading     = false;                   // Allow order_send at all
input bool   AllowRealAccount = false;                   // Allow order_send on a REAL account (keep false)
input long   MagicMin         = 70000000;                // Lowest magic number this bridge may trade/modify
input long   MagicMax         = 79999999;                // Highest magic number this bridge may trade/modify

bool g_warned_url   = false;
int  g_fail_streak  = 0;

//+------------------------------------------------------------------+
int OnInit()
  {
   if(StringLen(BridgeToken) < 32)
     {
      Print("MT5BridgeEA: BridgeToken must be at least 32 characters (python -m algotrade.cli gen-token)");
      return(INIT_PARAMETERS_INCORRECT);
     }
   if(StringFind(BridgeUrl, "http://127.0.0.1") != 0 && StringFind(BridgeUrl, "http://localhost") != 0)
      Print("MT5BridgeEA: WARNING BridgeUrl is not loopback. Only do this over a VPN/TLS tunnel you control.");
   if(MagicMin <= 0 || MagicMax < MagicMin)
     {
      Print("MT5BridgeEA: invalid magic range");
      return(INIT_PARAMETERS_INCORRECT);
     }
   EventSetMillisecondTimer(MathMax(PollMs, 50));
   PrintFormat("MT5BridgeEA %s started. trading=%s real=%s magic=[%I64d,%I64d]", EA_VERSION,
               AllowTrading ? "ALLOWED" : "disabled", AllowRealAccount ? "ALLOWED" : "disabled", MagicMin, MagicMax);
   return(INIT_SUCCEEDED);
  }

void OnDeinit(const int reason) { EventKillTimer(); }

//+------------------------------------------------------------------+
//| JSON helpers                                                     |
//+------------------------------------------------------------------+
string JStr(const string s)
  {
   string o = s;
   StringReplace(o, "\\", "\\\\");
   StringReplace(o, "\"", "\\\"");
   StringReplace(o, "\n", "\\n");
   StringReplace(o, "\r", "\\r");
   StringReplace(o, "\t", "\\t");
   return("\"" + o + "\"");
  }
string JNum(const double v)  { if(!MathIsValidNumber(v)) return("null"); return(DoubleToString(v, 8)); }
string JInt(const long v)    { return(IntegerToString(v)); }
string JU(const ulong v)     { return(StringFormat("%I64u", v)); }
string JBool(const bool v)   { return(v ? "true" : "false"); }
string KV(const string k, const string v) { return(JStr(k) + ":" + v); }

//+------------------------------------------------------------------+
//| params                                                           |
//+------------------------------------------------------------------+
string g_keys[];
string g_vals[];

void ParseParams(const string args)
  {
   ArrayResize(g_keys, 0);
   ArrayResize(g_vals, 0);
   if(StringLen(args) == 0) return;
   string pairs[];
   int n = StringSplit(args, '&', pairs);
   for(int i = 0; i < n; i++)
     {
      int eq = StringFind(pairs[i], "=");
      if(eq <= 0) continue;
      int m = ArraySize(g_keys);
      ArrayResize(g_keys, m + 1);
      ArrayResize(g_vals, m + 1);
      g_keys[m] = StringSubstr(pairs[i], 0, eq);
      g_vals[m] = StringSubstr(pairs[i], eq + 1);
     }
  }
bool   Has(const string k)  { for(int i = 0; i < ArraySize(g_keys); i++) if(g_keys[i] == k) return(true); return(false); }
string P(const string k, const string def = "") { for(int i = 0; i < ArraySize(g_keys); i++) if(g_keys[i] == k) return(g_vals[i]); return(def); }
long   PL(const string k, const long def = 0)   { return(Has(k) ? StringToInteger(P(k)) : def); }
double PD(const string k, const double def = 0) { return(Has(k) ? StringToDouble(P(k)) : def); }

ENUM_TIMEFRAMES ToTf(const string s)
  {
   if(s == "M1")  return(PERIOD_M1);
   if(s == "M5")  return(PERIOD_M5);
   if(s == "M15") return(PERIOD_M15);
   if(s == "M30") return(PERIOD_M30);
   if(s == "H1")  return(PERIOD_H1);
   if(s == "H4")  return(PERIOD_H4);
   if(s == "D1")  return(PERIOD_D1);
   return(PERIOD_CURRENT);
  }

long ServerOffset()
  {
   long off = (long)TimeTradeServer() - (long)TimeGMT();
   return((long)MathRound(off / 900.0) * 900);   // brokers use whole quarter hours
  }

//+------------------------------------------------------------------+
//| HTTP                                                             |
//+------------------------------------------------------------------+
bool Post(const string path, const string body, string &reply)
  {
   char data[], res[];
   string rh;
   int n = StringToCharArray(body, data, 0, WHOLE_ARRAY, CP_UTF8);
   if(n > 0) ArrayResize(data, n - 1);           // drop the NUL terminator
   string headers = "Content-Type: application/json\r\nX-Bridge-Token: " + BridgeToken + "\r\n";
   ResetLastError();
   int code = WebRequest("POST", BridgeUrl + path, headers, HttpTimeoutMs, data, res, rh);
   if(code == -1)
     {
      int err = GetLastError();
      if(err == 4014 && !g_warned_url)
        {
         Print("MT5BridgeEA: WebRequest blocked. Add ", BridgeUrl, " under Tools > Options > Expert Advisors > Allow WebRequest.");
         g_warned_url = true;
        }
      g_fail_streak++;
      if(g_fail_streak % 240 == 1) PrintFormat("MT5BridgeEA: bridge unreachable (err %d). Is the Python bridge running?", err);
      return(false);
     }
   if(code >= 1000)                              // terminal-side network error (e.g. 1001: nothing listening)
     {
      g_fail_streak++;
      if(g_fail_streak % 240 == 1) PrintFormat("MT5BridgeEA: bridge not running (code %d). Start it with python -m algotrade.cli ...", code);
      return(false);
     }
   g_fail_streak = 0;
   reply = CharArrayToString(res, 0, WHOLE_ARRAY, CP_UTF8);
   if(code != 200)
     {
      PrintFormat("MT5BridgeEA: %s -> HTTP %d %s", path, code, reply);
      return(false);
     }
   return(true);
  }

//+------------------------------------------------------------------+
//| Command handlers. Each returns the JSON for "data", or sets err. |
//+------------------------------------------------------------------+
string CmdTerminalInfo()
  {
   return("{" + KV("connected", JBool(TerminalInfoInteger(TERMINAL_CONNECTED) != 0)) + "," +
          KV("trade_allowed", JBool(TerminalInfoInteger(TERMINAL_TRADE_ALLOWED) != 0)) + "," +
          KV("name", JStr(TerminalInfoString(TERMINAL_NAME))) + "," +
          KV("company", JStr(TerminalInfoString(TERMINAL_COMPANY))) + "," +
          KV("path", JStr(TerminalInfoString(TERMINAL_PATH))) + "," +
          KV("build", JInt(TerminalInfoInteger(TERMINAL_BUILD))) + "," +
          KV("ping_us", JInt(TerminalInfoInteger(TERMINAL_PING_LAST))) + "," +
          KV("server_offset_s", JInt(ServerOffset())) + "}");
  }

string CmdAccountInfo()
  {
   return("{" + KV("login", JInt(AccountInfoInteger(ACCOUNT_LOGIN))) + "," +
          KV("name", JStr(AccountInfoString(ACCOUNT_NAME))) + "," +
          KV("server", JStr(AccountInfoString(ACCOUNT_SERVER))) + "," +
          KV("company", JStr(AccountInfoString(ACCOUNT_COMPANY))) + "," +
          KV("currency", JStr(AccountInfoString(ACCOUNT_CURRENCY))) + "," +
          KV("leverage", JInt(AccountInfoInteger(ACCOUNT_LEVERAGE))) + "," +
          KV("trade_mode", JInt(AccountInfoInteger(ACCOUNT_TRADE_MODE))) + "," +
          KV("margin_mode", JInt(AccountInfoInteger(ACCOUNT_MARGIN_MODE))) + "," +
          KV("balance", JNum(AccountInfoDouble(ACCOUNT_BALANCE))) + "," +
          KV("equity", JNum(AccountInfoDouble(ACCOUNT_EQUITY))) + "," +
          KV("profit", JNum(AccountInfoDouble(ACCOUNT_PROFIT))) + "," +
          KV("margin", JNum(AccountInfoDouble(ACCOUNT_MARGIN))) + "," +
          KV("margin_free", JNum(AccountInfoDouble(ACCOUNT_MARGIN_FREE))) + "," +
          KV("margin_level", JNum(AccountInfoDouble(ACCOUNT_MARGIN_LEVEL))) + "," +
          KV("trade_allowed", JBool(AccountInfoInteger(ACCOUNT_TRADE_ALLOWED) != 0)) + "," +
          KV("trade_expert", JBool(AccountInfoInteger(ACCOUNT_TRADE_EXPERT) != 0)) + "}");
  }

string CmdSymbols()
  {
   int n = SymbolsTotal(false);
   string s = "{\"symbols\":[";
   for(int i = 0; i < n; i++)
     {
      if(i > 0) StringAdd(s, ",");
      StringAdd(s, JStr(SymbolName(i, false)));
     }
   StringAdd(s, "]}");
   return(s);
  }

string Sessions(const string sym, const bool trade)
  {
   string s = "{";
   for(int d = 0; d < 7; d++)
     {
      if(d > 0) StringAdd(s, ",");
      StringAdd(s, JStr(IntegerToString(d)) + ":[");
      datetime from, to;
      uint idx = 0;
      bool first = true;
      while(trade ? SymbolInfoSessionTrade(sym, (ENUM_DAY_OF_WEEK)d, idx, from, to)
                  : SymbolInfoSessionQuote(sym, (ENUM_DAY_OF_WEEK)d, idx, from, to))
        {
         if(!first) StringAdd(s, ",");
         StringAdd(s, "[" + JInt((long)from) + "," + JInt((long)to) + "]");
         first = false;
         idx++;
        }
      StringAdd(s, "]");
     }
   StringAdd(s, "}");
   return(s);
  }

bool SymbolExists(const string sym) { return(SymbolInfoInteger(sym, SYMBOL_EXIST) != 0); }

string CmdSymbolInfo(const string sym, string &err)
  {
   if(!SymbolExists(sym)) { err = "unknown symbol " + sym; return(""); }
   return("{" + KV("name", JStr(sym)) + "," +
          KV("description", JStr(SymbolInfoString(sym, SYMBOL_DESCRIPTION))) + "," +
          KV("path", JStr(SymbolInfoString(sym, SYMBOL_PATH))) + "," +
          KV("visible", JBool(SymbolInfoInteger(sym, SYMBOL_VISIBLE) != 0)) + "," +
          KV("digits", JInt(SymbolInfoInteger(sym, SYMBOL_DIGITS))) + "," +
          KV("point", JNum(SymbolInfoDouble(sym, SYMBOL_POINT))) + "," +
          KV("trade_tick_size", JNum(SymbolInfoDouble(sym, SYMBOL_TRADE_TICK_SIZE))) + "," +
          KV("trade_tick_value", JNum(SymbolInfoDouble(sym, SYMBOL_TRADE_TICK_VALUE))) + "," +
          KV("trade_tick_value_profit", JNum(SymbolInfoDouble(sym, SYMBOL_TRADE_TICK_VALUE_PROFIT))) + "," +
          KV("trade_tick_value_loss", JNum(SymbolInfoDouble(sym, SYMBOL_TRADE_TICK_VALUE_LOSS))) + "," +
          KV("trade_contract_size", JNum(SymbolInfoDouble(sym, SYMBOL_TRADE_CONTRACT_SIZE))) + "," +
          KV("volume_min", JNum(SymbolInfoDouble(sym, SYMBOL_VOLUME_MIN))) + "," +
          KV("volume_max", JNum(SymbolInfoDouble(sym, SYMBOL_VOLUME_MAX))) + "," +
          KV("volume_step", JNum(SymbolInfoDouble(sym, SYMBOL_VOLUME_STEP))) + "," +
          KV("trade_stops_level", JInt(SymbolInfoInteger(sym, SYMBOL_TRADE_STOPS_LEVEL))) + "," +
          KV("trade_freeze_level", JInt(SymbolInfoInteger(sym, SYMBOL_TRADE_FREEZE_LEVEL))) + "," +
          KV("trade_mode", JInt(SymbolInfoInteger(sym, SYMBOL_TRADE_MODE))) + "," +
          KV("trade_exemode", JInt(SymbolInfoInteger(sym, SYMBOL_TRADE_EXEMODE))) + "," +
          KV("filling_mode", JInt(SymbolInfoInteger(sym, SYMBOL_FILLING_MODE))) + "," +
          KV("order_mode", JInt(SymbolInfoInteger(sym, SYMBOL_ORDER_MODE))) + "," +
          KV("currency_base", JStr(SymbolInfoString(sym, SYMBOL_CURRENCY_BASE))) + "," +
          KV("currency_profit", JStr(SymbolInfoString(sym, SYMBOL_CURRENCY_PROFIT))) + "," +
          KV("currency_margin", JStr(SymbolInfoString(sym, SYMBOL_CURRENCY_MARGIN))) + "," +
          KV("spread", JInt(SymbolInfoInteger(sym, SYMBOL_SPREAD))) + "," +
          KV("spread_float", JBool(SymbolInfoInteger(sym, SYMBOL_SPREAD_FLOAT) != 0)) + "," +
          KV("swap_mode", JInt(SymbolInfoInteger(sym, SYMBOL_SWAP_MODE))) + "," +
          KV("swap_long", JNum(SymbolInfoDouble(sym, SYMBOL_SWAP_LONG))) + "," +
          KV("swap_short", JNum(SymbolInfoDouble(sym, SYMBOL_SWAP_SHORT))) + "," +
          KV("swap_rollover3days", JInt(SymbolInfoInteger(sym, SYMBOL_SWAP_ROLLOVER3DAYS))) + "," +
          KV("bid", JNum(SymbolInfoDouble(sym, SYMBOL_BID))) + "," +
          KV("ask", JNum(SymbolInfoDouble(sym, SYMBOL_ASK))) + "," +
          KV("sessions_quote", Sessions(sym, false)) + "," +
          KV("sessions_trade", Sessions(sym, true)) + "}");
  }

string CmdTick(const string sym, string &err)
  {
   MqlTick t;
   if(!SymbolExists(sym) || !SymbolInfoTick(sym, t)) { err = "no tick for " + sym + " err " + IntegerToString(GetLastError()); return(""); }
   return("{" + KV("time_msc", JInt(t.time_msc)) + "," + KV("bid", JNum(t.bid)) + "," + KV("ask", JNum(t.ask)) + "," +
          KV("last", JNum(t.last)) + "," + KV("volume", JNum(t.volume_real)) + "}");
  }

string RatesJson(MqlRates &r[], const int n)
  {
   string s = "{\"rows\":[";
   for(int i = 0; i < n; i++)
     {
      if(i > 0) StringAdd(s, ",");
      StringAdd(s, "[" + JInt((long)r[i].time) + "," + JNum(r[i].open) + "," + JNum(r[i].high) + "," + JNum(r[i].low) + "," +
                JNum(r[i].close) + "," + JInt(r[i].tick_volume) + "," + JInt(r[i].spread) + "," + JInt(r[i].real_volume) + "]");
     }
   StringAdd(s, "]}");
   return(s);
  }

string CmdRates(string &err)
  {
   string sym = P("symbol");
   ENUM_TIMEFRAMES tf = ToTf(P("tf"));
   if(tf == PERIOD_CURRENT) { err = "bad timeframe " + P("tf"); return(""); }
   MqlRates r[];
   ArraySetAsSeries(r, false);
   int n = CopyRates(sym, tf, (int)PL("start"), (int)PL("count", 100), r);
   if(n < 0) { err = "CopyRates failed err " + IntegerToString(GetLastError()); return(""); }
   return(RatesJson(r, n));
  }

string CmdRatesRange(string &err)
  {
   string sym = P("symbol");
   ENUM_TIMEFRAMES tf = ToTf(P("tf"));
   if(tf == PERIOD_CURRENT) { err = "bad timeframe " + P("tf"); return(""); }
   MqlRates r[];
   ArraySetAsSeries(r, false);
   int n = CopyRates(sym, tf, (datetime)PL("frm"), (datetime)PL("to"), r);
   if(n < 0) { err = "CopyRates(range) failed err " + IntegerToString(GetLastError()); return(""); }
   return(RatesJson(r, n));
  }

string CmdTicksRange(string &err)
  {
   string sym = P("symbol");
   MqlTick t[];
   int n = CopyTicksRange(sym, t, COPY_TICKS_ALL, (ulong)PL("frm"), (ulong)PL("to"));
   if(n < 0) { err = "CopyTicksRange failed err " + IntegerToString(GetLastError()); return(""); }
   bool truncated = false;
   if(n > MAX_TICK_ROWS)
     {
      // cut on a millisecond boundary so the caller can resume at last_ms+1 without losing ticks
      int cut = MAX_TICK_ROWS;
      while(cut > 1 && t[cut - 1].time_msc == t[cut].time_msc) cut--;
      n = cut;
      truncated = true;
     }
   string s = "{" + KV("truncated", JBool(truncated)) + ",\"rows\":[";
   for(int i = 0; i < n; i++)
     {
      if(i > 0) StringAdd(s, ",");
      StringAdd(s, "[" + JInt(t[i].time_msc) + "," + JNum(t[i].bid) + "," + JNum(t[i].ask) + "," + JNum(t[i].last) + "," +
                JNum(t[i].volume_real) + "," + JInt(t[i].flags) + "]");
     }
   StringAdd(s, "]}");
   return(s);
  }

string CmdPositions()
  {
   string filter = P("symbol");
   string s = "{\"rows\":[";
   bool first = true;
   for(int i = 0; i < PositionsTotal(); i++)
     {
      ulong tk = PositionGetTicket(i);
      if(tk == 0) continue;
      string sym = PositionGetString(POSITION_SYMBOL);
      if(filter != "" && sym != filter) continue;
      if(!first) StringAdd(s, ",");
      first = false;
      StringAdd(s, "{" + KV("ticket", JU(tk)) + "," + KV("symbol", JStr(sym)) + "," +
                KV("type", JInt(PositionGetInteger(POSITION_TYPE))) + "," +
                KV("volume", JNum(PositionGetDouble(POSITION_VOLUME))) + "," +
                KV("price_open", JNum(PositionGetDouble(POSITION_PRICE_OPEN))) + "," +
                KV("sl", JNum(PositionGetDouble(POSITION_SL))) + "," + KV("tp", JNum(PositionGetDouble(POSITION_TP))) + "," +
                KV("price_current", JNum(PositionGetDouble(POSITION_PRICE_CURRENT))) + "," +
                KV("profit", JNum(PositionGetDouble(POSITION_PROFIT))) + "," +
                KV("swap", JNum(PositionGetDouble(POSITION_SWAP))) + "," +
                KV("magic", JInt(PositionGetInteger(POSITION_MAGIC))) + "," +
                KV("comment", JStr(PositionGetString(POSITION_COMMENT))) + "," +
                KV("time", JInt(PositionGetInteger(POSITION_TIME))) + "," +
                KV("identifier", JInt(PositionGetInteger(POSITION_IDENTIFIER))) + "}");
     }
   StringAdd(s, "]}");
   return(s);
  }

string CmdOrders()
  {
   string filter = P("symbol");
   string s = "{\"rows\":[";
   bool first = true;
   for(int i = 0; i < OrdersTotal(); i++)
     {
      ulong tk = OrderGetTicket(i);
      if(tk == 0) continue;
      string sym = OrderGetString(ORDER_SYMBOL);
      if(filter != "" && sym != filter) continue;
      if(!first) StringAdd(s, ",");
      first = false;
      StringAdd(s, "{" + KV("ticket", JU(tk)) + "," + KV("symbol", JStr(sym)) + "," +
                KV("type", JInt(OrderGetInteger(ORDER_TYPE))) + "," +
                KV("volume_current", JNum(OrderGetDouble(ORDER_VOLUME_CURRENT))) + "," +
                KV("price_open", JNum(OrderGetDouble(ORDER_PRICE_OPEN))) + "," +
                KV("sl", JNum(OrderGetDouble(ORDER_SL))) + "," + KV("tp", JNum(OrderGetDouble(ORDER_TP))) + "," +
                KV("magic", JInt(OrderGetInteger(ORDER_MAGIC))) + "," +
                KV("comment", JStr(OrderGetString(ORDER_COMMENT))) + "," +
                KV("time_setup", JInt(OrderGetInteger(ORDER_TIME_SETUP))) + "}");
     }
   StringAdd(s, "]}");
   return(s);
  }

string CmdHistoryDeals(string &err)
  {
   if(!HistorySelect((datetime)PL("frm"), (datetime)PL("to"))) { err = "HistorySelect failed"; return(""); }
   string s = "{\"rows\":[";
   int n = HistoryDealsTotal();
   for(int i = 0; i < n; i++)
     {
      ulong tk = HistoryDealGetTicket(i);
      if(i > 0) StringAdd(s, ",");
      StringAdd(s, "{" + KV("ticket", JU(tk)) + "," +
                KV("order", JInt(HistoryDealGetInteger(tk, DEAL_ORDER))) + "," +
                KV("position_id", JInt(HistoryDealGetInteger(tk, DEAL_POSITION_ID))) + "," +
                KV("symbol", JStr(HistoryDealGetString(tk, DEAL_SYMBOL))) + "," +
                KV("type", JInt(HistoryDealGetInteger(tk, DEAL_TYPE))) + "," +
                KV("entry", JInt(HistoryDealGetInteger(tk, DEAL_ENTRY))) + "," +
                KV("volume", JNum(HistoryDealGetDouble(tk, DEAL_VOLUME))) + "," +
                KV("price", JNum(HistoryDealGetDouble(tk, DEAL_PRICE))) + "," +
                KV("profit", JNum(HistoryDealGetDouble(tk, DEAL_PROFIT))) + "," +
                KV("commission", JNum(HistoryDealGetDouble(tk, DEAL_COMMISSION))) + "," +
                KV("swap", JNum(HistoryDealGetDouble(tk, DEAL_SWAP))) + "," +
                KV("fee", JNum(HistoryDealGetDouble(tk, DEAL_FEE))) + "," +
                KV("magic", JInt(HistoryDealGetInteger(tk, DEAL_MAGIC))) + "," +
                KV("comment", JStr(HistoryDealGetString(tk, DEAL_COMMENT))) + "," +
                KV("time", JInt(HistoryDealGetInteger(tk, DEAL_TIME))) + "}");
     }
   StringAdd(s, "]}");
   return(s);
  }

void BuildRequest(MqlTradeRequest &req)
  {
   ZeroMemory(req);
   req.action       = (ENUM_TRADE_REQUEST_ACTIONS)(int)PL("action");
   req.symbol       = P("symbol");
   req.volume       = PD("volume");
   req.type         = (ENUM_ORDER_TYPE)(int)PL("type");
   req.price        = PD("price");
   req.sl           = PD("sl");
   req.tp           = PD("tp");
   req.deviation    = (ulong)PL("deviation", 20);
   req.magic        = (ulong)PL("magic");
   req.comment      = P("comment");
   req.type_filling = (ENUM_ORDER_TYPE_FILLING)(int)PL("filling");
   req.type_time    = (ENUM_ORDER_TYPE_TIME)(int)PL("type_time");
   req.position     = (ulong)PL("position");
   req.order        = (ulong)PL("order");
  }

string CmdOrderCheck()
  {
   MqlTradeRequest req;
   MqlTradeCheckResult cr;
   BuildRequest(req);
   ZeroMemory(cr);
   if(!OrderCheck(req, cr)) { /* rejection is reported through cr.retcode below */ }
   return("{" + KV("retcode", JInt(cr.retcode)) + "," + KV("comment", JStr(cr.comment)) + "," +
          KV("balance", JNum(cr.balance)) + "," + KV("equity", JNum(cr.equity)) + "," + KV("profit", JNum(cr.profit)) + "," +
          KV("margin", JNum(cr.margin)) + "," + KV("margin_free", JNum(cr.margin_free)) + "," +
          KV("margin_level", JNum(cr.margin_level)) + "}");
  }

// Read-only: the broker's own P&L for a hypothetical position (used for position sizing).
string CmdCalcProfit(string &err)
  {
   double profit = 0;
   ENUM_ORDER_TYPE t = (PL("type", 0) == 1) ? ORDER_TYPE_SELL : ORDER_TYPE_BUY;
   if(!OrderCalcProfit(t, P("symbol"), PD("volume", 1.0), PD("price_open"), PD("price_close"), profit))
     { err = "OrderCalcProfit failed err " + IntegerToString(GetLastError()); return(""); }
   return("{" + KV("profit", JNum(profit)) + "}");
  }

bool MagicOk(const long magic) { return(magic >= MagicMin && magic <= MagicMax); }

string CmdOrderSend(string &err)
  {
   if(!AllowTrading) { err = "trading disabled in EA inputs (AllowTrading=false)"; return(""); }
   if(AccountInfoInteger(ACCOUNT_TRADE_MODE) != ACCOUNT_TRADE_MODE_DEMO && !AllowRealAccount)
     { err = "account is not DEMO and AllowRealAccount=false"; return(""); }
   MqlTradeRequest req;
   MqlTradeResult  res;
   BuildRequest(req);
   ZeroMemory(res);
   if(!MagicOk((long)req.magic)) { err = "magic outside the bridge's allowed range"; return(""); }
   // Never touch positions/orders that belong to a human or another EA.
   if(req.position > 0)
     {
      if(!PositionSelectByTicket(req.position)) { err = "position not found"; return(""); }
      if(!MagicOk(PositionGetInteger(POSITION_MAGIC))) { err = "position not owned by this bridge"; return(""); }
     }
   if(req.order > 0)
     {
      if(!OrderSelect(req.order)) { err = "order not found"; return(""); }
      if(!MagicOk(OrderGetInteger(ORDER_MAGIC))) { err = "order not owned by this bridge"; return(""); }
     }
   bool sent = OrderSend(req, res);
   PrintFormat("MT5BridgeEA order_send action=%d %s vol=%.2f -> retcode=%u deal=%I64u order=%I64u (%s)",
               req.action, req.symbol, req.volume, res.retcode, res.deal, res.order, sent ? "sent" : "failed");
   return("{" + KV("retcode", JInt(res.retcode)) + "," + KV("comment", JStr(res.comment)) + "," +
          KV("order", JU(res.order)) + "," + KV("deal", JU(res.deal)) + "," + KV("volume", JNum(res.volume)) + "," +
          KV("price", JNum(res.price)) + "," + KV("request_id", JInt(res.request_id)) + "}");
  }

//+------------------------------------------------------------------+
string Execute(const string ctype, string &err)
  {
   err = "";
   if(ctype == "terminal_info") return(CmdTerminalInfo());
   if(ctype == "account_info")  return(CmdAccountInfo());
   if(ctype == "symbols")       return(CmdSymbols());
   if(ctype == "symbol_info")   return(CmdSymbolInfo(P("symbol"), err));
   if(ctype == "symbol_select") return("{" + KV("selected", JBool(SymbolSelect(P("symbol"), PL("enable", 1) != 0))) + "}");
   if(ctype == "tick")          return(CmdTick(P("symbol"), err));
   if(ctype == "rates")         return(CmdRates(err));
   if(ctype == "rates_range")   return(CmdRatesRange(err));
   if(ctype == "ticks_range")   return(CmdTicksRange(err));
   if(ctype == "positions")     return(CmdPositions());
   if(ctype == "orders")        return(CmdOrders());
   if(ctype == "history_deals") return(CmdHistoryDeals(err));
   if(ctype == "order_check")   return(CmdOrderCheck());
   if(ctype == "calc_profit")   return(CmdCalcProfit(err));
   if(ctype == "order_send")    return(CmdOrderSend(err));
   err = "unknown command " + ctype;
   return("");
  }

void OnTimer()
  {
   string hb = "{" + KV("protocol", JInt(PROTOCOL_VERSION)) + "," + KV("ea_version", JStr(EA_VERSION)) + "," +
               KV("terminal_connected", JBool(TerminalInfoInteger(TERMINAL_CONNECTED) != 0)) + "," +
               KV("allow_trading", JBool(AllowTrading)) + "," + KV("allow_real", JBool(AllowRealAccount)) + "," +
               KV("server_offset_s", JInt(ServerOffset())) + "}";
   string reply;
   if(!Post("/bridge/v1/poll", hb, reply)) return;
   string lines[];
   int n = StringSplit(reply, '\n', lines);
   for(int i = 0; i < n; i++)
     {
      if(StringLen(lines[i]) == 0) continue;
      string f[];
      if(StringSplit(lines[i], '\t', f) < 2) continue;
      ParseParams(ArraySize(f) > 2 ? f[2] : "");
      string err;
      string data = Execute(f[1], err);
      string body = (err == "")
                    ? "{" + KV("id", JStr(f[0])) + ",\"ok\":true," + KV("data", data) + "}"
                    : "{" + KV("id", JStr(f[0])) + ",\"ok\":false," + KV("error", JStr(err)) + "}";
      string ack;
      Post("/bridge/v1/result", body, ack);
     }
  }
//+------------------------------------------------------------------+
