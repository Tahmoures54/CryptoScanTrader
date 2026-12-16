"""Interactive strategy lab for Binance historical research (never places orders)."""
from __future__ import annotations
import json, logging, threading, tkinter as tk
from tkinter import filedialog, messagebox, ttk
from backtesting.strategy_research import BinanceHistoricalDataProvider, ResearchConfig, compare_strategies, validate_custom_strategy

log=logging.getLogger(__name__)
STRATEGIES=[("indicator_rsi","RSI Re-entry"),("indicator_macd","MACD Crossover"),("indicator_bollinger","Bollinger Re-entry"),("indicator_combo","Indicator Confluence"),("advanced","Original Advanced"),("composite","Composite"),("momentum","Momentum"),("mean_reversion","Mean Reversion"),("trend_pullback","Trend Pullback"),("breakout","Breakout")]
INDICATORS=["RSI","MACD","MACD Signal","EMA_20","EMA_50","EMA_200","BB Upper","BB Lower","BB Middle","ADX","ATR","Stochastic_K"]
OPERATORS=["<","<=",">",">=","above indicator","below indicator","cross above","cross below"]

class StrategyLabWindow(tk.Toplevel):
    """Research-only UI. It has no order execution or API-key input."""
    def __init__(self,parent):
        super().__init__(parent); self.title("Strategy Research Lab | Binance Spot")
        self.geometry("1080x790"); self.minsize(920,680)
        self._running=False; self._last_result=None; self._rules={"entry":[],"exit":[]}; self._build()

    def _build(self):
        root=ttk.Frame(self,padding=12); root.pack(fill="both",expand=True)
        ttk.Label(root,text="Strategy Research Lab",font=("Segoe UI",18,"bold")).pack(anchor="w")
        ttk.Label(root,text="Download completed public Binance candles, compare built-in strategies and test custom AND/OR rules. No trading permissions are used.",wraplength=1000).pack(anchor="w",pady=(2,10))
        data=ttk.LabelFrame(root,text="Market and cost assumptions",padding=8); data.pack(fill="x")
        self.v={k:tk.StringVar(value=value) for k,value in {"symbol":"BTC/USDT","timeframe":"1h","days":"180","capital":"10000","position":"10","fee":"0.1","slippage":"0.05","stop":"3","target":"6"}.items()}
        fields=[("Symbol","symbol"),("Timeframe","timeframe"),("Days","days"),("Capital $","capital"),("Position %","position"),("Fee % / side","fee"),("Slippage % / side","slippage"),("Stop %","stop"),("Target %","target")]
        for i,(label,key) in enumerate(fields):
            row,col=divmod(i,5); ttk.Label(data,text=label).grid(row=row*2,column=col,sticky="w",padx=4)
            ttk.Entry(data,textvariable=self.v[key],width=13).grid(row=row*2+1,column=col,sticky="w",padx=4,pady=(0,5))
        body=ttk.Frame(root); body.pack(fill="both",expand=True,pady=8)
        left=ttk.LabelFrame(body,text="Compare strategies",padding=8); left.pack(side="left",fill="y",padx=(0,8))
        self.lst=tk.Listbox(left,selectmode="multiple",height=11,width=29,exportselection=False)
        for key,label in STRATEGIES:self.lst.insert("end",f"{label} [{key}]")
        self.lst.pack()
        for i in range(4):self.lst.selection_set(i)
        self.use_custom=tk.BooleanVar(value=True); ttk.Checkbutton(left,text="Include custom strategy",variable=self.use_custom).pack(anchor="w",pady=8)
        right=ttk.Frame(body);right.pack(side="left",fill="both",expand=True)
        self._rule_group(right,"entry","Entry conditions (open LONG)");self._rule_group(right,"exit","Exit conditions (close LONG)")
        actions=ttk.Frame(root);actions.pack(fill="x")
        self.run_btn=ttk.Button(actions,text="Download Binance data and compare",command=self._start);self.run_btn.pack(side="left")
        ttk.Button(actions,text="Export JSON report",command=self._export).pack(side="left",padx=8)
        self.status=tk.StringVar(value="Ready. Public data only; no API key or order execution.")
        ttk.Label(root,textvariable=self.status,wraplength=1000).pack(anchor="w",pady=5)
        results=ttk.LabelFrame(root,text="Results and market-regime comparison",padding=8);results.pack(fill="both",expand=True)
        cols=("strategy","ret","trades","win","pf","dd","sharpe","fees");self.tree=ttk.Treeview(results,columns=cols,show="headings",height=7)
        heads={"strategy":"Strategy","ret":"Net return %","trades":"Trades","win":"Win rate %","pf":"Profit factor","dd":"Max DD %","sharpe":"Sharpe","fees":"Fees paid"}
        for col,heading in heads.items():self.tree.heading(col,text=heading);self.tree.column(col,width=120 if col=="strategy" else 90,anchor="center")
        self.tree.pack(fill="both",expand=True)
        self.regimes=tk.Text(results,height=7,wrap="word");self.regimes.pack(fill="x",pady=(6,0))
        self.regimes.insert("end","Bullish, bearish and sideways breakdown will appear here.");self.regimes.configure(state="disabled")
        ttk.Label(root,text="Spot-long simulation; signals use completed candles and enter at the next candle open. Fees/slippage apply on both sides. If stop and target are both touched in one candle, stop-loss is assumed first. Historical results do not predict future returns.",wraplength=1000).pack(anchor="w",pady=(8,0))

    def _rule_group(self,parent,side,title):
        box=ttk.LabelFrame(parent,text=title,padding=7);box.pack(fill="x",pady=(0,7))
        logic=tk.StringVar(value="AND");ttk.Label(box,text="Combine:").grid(row=0,column=0,sticky="w")
        ttk.Combobox(box,textvariable=logic,values=("AND","OR"),state="readonly",width=7).grid(row=0,column=1,sticky="w")
        self._rules[side].append({"logic":logic})
        for i in range(3):
            ind=tk.StringVar(value=("RSI" if i==0 else "MACD" if i==1 else "EMA_20"))
            if side == "entry":
                op_value = "<" if i == 0 else "above indicator"
                right_value = "30" if i == 0 else ("MACD Signal" if i == 1 else "EMA_50")
            else:
                op_value = ">" if i == 0 else "below indicator"
                right_value = "70" if i == 0 else ("MACD Signal" if i == 1 else "EMA_50")
            op=tk.StringVar(value=op_value)
            val=tk.StringVar(value=right_value);r=i+1
            ttk.Combobox(box,textvariable=ind,values=INDICATORS,state="readonly",width=14).grid(row=r,column=0,padx=2,pady=2)
            ttk.Combobox(box,textvariable=op,values=OPERATORS,state="readonly",width=17).grid(row=r,column=1,padx=2,pady=2)
            ttk.Entry(box,textvariable=val,width=16).grid(row=r,column=2,padx=2,pady=2)
            self._rules[side].append({"indicator":ind,"operator":op,"value":val})

    def _custom(self):
        mapping={"<":"lt","<=":"lte",">":"gt",">=":"gte","above indicator":"gt_indicator","below indicator":"lt_indicator","cross above":"cross_above","cross below":"cross_below"}
        spec={}
        for side in ("entry","exit"):
            group=self._rules[side];conditions=[]
            for row in group[1:]:
                raw=row["value"].get().strip()
                if not raw:continue
                op=mapping[row["operator"].get()];rule={"indicator":row["indicator"].get(),"operator":op}
                if op in {"gt_indicator","lt_indicator","cross_above","cross_below"}:
                    if raw not in INDICATORS:raise ValueError(f"{side}: use a supported indicator name in the right-hand field.")
                    rule["crosses"]=raw
                else:rule["value"]=float(raw)
                conditions.append(rule)
            if not conditions:raise ValueError(f"Add at least one {side} condition.")
            spec[side]={"logic":group[0]["logic"].get(),"conditions":conditions}
        return validate_custom_strategy(spec)

    def _start(self):
        if self._running:return
        try:
            cfg=ResearchConfig(symbol=self.v["symbol"].get().strip().upper(),timeframe=self.v["timeframe"].get().strip(),days=int(self.v["days"].get()),initial_capital=float(self.v["capital"].get()),position_size_pct=float(self.v["position"].get()),commission_pct=float(self.v["fee"].get()),slippage_pct=float(self.v["slippage"].get()),stop_loss_pct=float(self.v["stop"].get()),take_profit_pct=float(self.v["target"].get()))
            cfg.validate();selected=[STRATEGIES[i][0] for i in self.lst.curselection()]
            custom=self._custom() if self.use_custom.get() else None
            if custom is not None:selected.append("custom")
            if not selected:raise ValueError("Select at least one strategy.")
        except Exception as exc:messagebox.showerror("Invalid setup",str(exc),parent=self);return
        self._running=True;self.run_btn.configure(state="disabled");self.status.set("Fetching completed Binance candles and running simulations…")
        threading.Thread(target=self._worker,args=(cfg,selected,custom),daemon=True).start()

    def _worker(self,cfg,selected,custom):
        try:
            frame=BinanceHistoricalDataProvider().fetch(cfg.symbol,cfg.timeframe,cfg.days)
            report=compare_strategies(frame,cfg,selected,custom);self.after(0,lambda:self._display(report))
        except Exception as exc:
            log.exception("Strategy research failed");self.after(0,lambda:self.status.set(f"Research failed: {exc}"))
        finally:self._running=False;self.after(0,lambda:self.run_btn.configure(state="normal"))

    def _display(self,report):
        self._last_result=report;self.tree.delete(*self.tree.get_children());lines=[]
        for item in report["results"]:
            pf=item["profit_factor"]
            self.tree.insert("","end",values=(item["strategy"],f'{item["net_return_pct"]:.2f}',item["total_trades"],f'{item["win_rate_pct"]:.1f}',"∞" if pf is None else f"{pf:.2f}",f'{item["max_drawdown_pct"]:.2f}',f'{item["sharpe_ratio"]:.2f}',f'{item["fees_paid"]:.2f}'))
            lines.append(f'[{item["strategy"]}]')
            for regime,stats in item["by_regime"].items():lines.append(f'  {regime}: trades={stats["trades"]}, PnL={stats["net_pnl"]:.2f}, win={stats["win_rate_pct"]:.1f}%, PF={stats["profit_factor"]}')
        self.regimes.configure(state="normal");self.regimes.delete("1.0","end");self.regimes.insert("end","\n".join(lines));self.regimes.configure(state="disabled")
        self.status.set(f'{report["symbol"]} {report["timeframe"]}: {len(report["results"])} strategy runs complete. '+report["warning"])

    def _export(self):
        if not self._last_result:messagebox.showinfo("No report","Run a comparison first.",parent=self);return
        path=filedialog.asksaveasfilename(parent=self,defaultextension=".json",filetypes=[("JSON","*.json")],initialfile="strategy_research_report.json")
        if not path:return
        with open(path,"w",encoding="utf-8") as stream:json.dump(self._last_result,stream,ensure_ascii=False,indent=2,default=str)
        messagebox.showinfo("Exported",f"Report saved to:\n{path}",parent=self)
