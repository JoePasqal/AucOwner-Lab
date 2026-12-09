# Карта кода AucOwner Local Lab 0.4.36

Автоматически составлено по AST эталонных Python-файлов. Номера строк относятся к `REFERENCE_0436/files/`. После изменения кода они могут сдвинуться.

## Локальные HTTP-маршруты

Список получен из условий Handler._get/_post. Query-параметры и точная валидация находятся в коде. В таблице перечислены вызовы непосредственного обработчика, а не обещание выполнить задачу синхронно.

| Метод | Ветка маршрута | Вызовы обработчика | Строка app.py |
| --- | --- | --- | --- |
| GET | `path in ('/', '/index.html')` | `self.reply` | 1223 |
| GET | `path in ('/app.js', '/trade-plan.js', '/watch.js', '/trades.js', '/chart.js', '/market-assistant.js', '/history-ui.js', '/journal-stats.js', '/personal-trades.js', '/style.css')` | `self.reply` | 1226 |
| GET | `path == '/api/report-sales'` | `self.reply`, `self.state.catalog_allowed` | 1228 |
| GET | `path == '/api/trade-choices'` | `self.reply`, `self.state.trade_choices` | 1244 |
| GET | `path == '/api/state'` | `self.reply`, `self.state.view` | 1249 |
| GET | `path == '/api/watch-choices'` | `self.reply`, `self.state.catalog_choices` | 1253 |
| GET | `path.startswith('/image/')` | `self.reply`, `self.state.trades.positions.values`, `self.state.watch.view`, `self.state.catalog.image` | 1258 |
| GET | `path.startswith('/export/')` | `self.reply`, `self.state.guard_item` | 1278 |
| POST | `path == '/api/connect'` | `self.state.connect_profile` | 1315 |
| POST | `path == '/api/trade-create'` | `self.state.trade_create`, `self.reply` | 1317 |
| POST | `path == '/api/boost-recheck'` | `self.state.start_boost_recheck` | 1320 |
| POST | `path == '/api/boost-recheck-stop'` | `self.state.secondary_stop.set` | 1322 |
| POST | `path == '/api/boost-start'` | `self.state.start_boost` | 1324 |
| POST | `path == '/api/boost-stop'` | `self.state.stop_boost` | 1326 |
| POST | `path == '/api/boost-settings'` | `self.state.boost.configure`, `self.state.fast.inventory_due.clear`, `self.state.fast.wake.set` | 1328 |
| POST | `path == '/api/feed-start'` | `self.state.configure_fast` | 1332 |
| POST | `path == '/api/feed-settings'` | `self.state.configure_fast` | 1334 |
| POST | `path == '/api/feed-stop'` | `self.state.fast.stop` | 1336 |
| POST | `path == '/api/market-assistant'` | `self.reply`, `self.state.assistant_view` | 1338 |
| POST | `path == '/api/selection-refresh'` | `self.state.start_market_refresh` | 1340 |
| POST | `path == '/api/selection-refresh-stop'` | `self.state.secondary_stop.set` | 1342 |
| POST | `path == '/api/position-market-refresh'` | `self.state.refresh_position_market` | 1344 |
| POST | `path == '/api/trade-update'` | `self.state.trades.update` | 1346 |
| POST | `path == '/api/trade-balance'` | `self.state.trades.set_balance` | 1348 |
| POST | `path == '/api/trade-clone'` | `self.state.trades.clone`, `self.reply` | 1352 |
| POST | `path == '/api/trade-delete'` | `self.state.trades.remove` | 1355 |
| POST | `path == '/api/trade-sell'` | `self.state.trades.sell`, `self.reply` | 1357 |
| POST | `path == '/api/watch-add-many'` | `self.state.watch_add_many`, `self.reply` | 1360 |
| POST | `path == '/api/watch-add'` | `self.state.watch_add` | 1363 |
| POST | `path == '/api/watch-start'` | `self.state.watch.start` | 1365 |
| POST | `path == '/api/watch-pause'` | `self.state.watch.pause` | 1367 |
| POST | `path == '/api/watch-remove'` | `self.state.watch.remove` | 1369 |
| POST | `path == '/api/notification-test'` | `self.state.notifier.notify`, `self.state.notifier.status` | 1371 |
| POST | `path == '/api/sound-settings'` | `self.state.sounds.configure` | 1374 |
| POST | `path == '/api/sound-test'` | `self.state.sounds.play`, `self.state.sounds.status` | 1376 |
| POST | `path == '/api/ai-settings'` | `self.state.ai.configure`, `self.state.log` | 1379 |
| POST | `path == '/api/explain'` | `self.state.start`, `self.state.explain_report` | 1384 |
| POST | `path == '/api/catalog'` | `self.state.start`, `self.state.load_catalog` | 1386 |
| POST | `path == '/api/verify-catalog'` | `self.state.start`, `self.state.verify_catalog` | 1388 |
| POST | `path == '/api/deepen'` | `self.state.start`, `self.state.deepen` | 1390 |
| POST | `path == '/api/auto-start'` | `self.state.auto_start` | 1392 |
| POST | `path == '/api/auto-stop'` | `self.state.auto.stop` | 1394 |
| POST | `path == '/api/auto-priority'` | `self.state.auto_priority` | 1396 |
| POST | `path == '/api/scan'` | `self.state.auto.view`, `self.state.auto_priority`, `self.state.start`, `self.state.scan` | 1398 |
| POST | `path == '/api/refresh-analysis'` | `self.state.start`, `self.state.refresh_analysis` | 1402 |
| POST | `path == '/api/analyze'` | `self.state.start` | 1404 |
| POST | `path == '/api/analyze-batch'` | `self.state.start`, `self.state.batch_analysis` | 1408 |
| POST | `path == '/api/show-report'` | `self.state.show_report` | 1410 |
| POST | `path == '/api/stop'` | `self.state.auto.stop`, `self.state.stop.set`, `self.state.log` | 1412 |
| POST | `path == '/api/resources'` | `self.reply` | 1416 |
| POST | `path == '/api/shutdown'` | `self.state.stop.set` | 1432 |

## Ключевые стандартные значения анализа

Это значения `valid_settings`, а не сохранённые значения пользователя.

| Параметр | По умолчанию | Минимум | Максимум |
| --- | ---: | ---: | ---: |
| `fee` | 5 | 0 | 50 |
| `min_return` | 10 | 0 | 1000 |
| `max_price` | 0 | 0 | 1000000000000000.0 |
| `min_amount` | 1 | 1 | 1000000000.0 |
| `max_amount` | 1000000000.0 | 1 | 1000000000.0 |
| `utc_offset_minutes` | 0 | -840 | 840 |
| `days` | 90 | 7 | 365 |
| `pages` | 5 | 1 | 200 |
| `item_limit` | 20 | 1 | 40 |
| `request_budget` | 120 | 1 | 300 |

## Карта символов Python

Для изучения поведения начинай с публичного метода и затем читай его зависимости. Наличие метода само по себе не означает, что он показан в текущем UI.

### analysis.py

| Символ | Строка |
| --- | ---: |
| `measure_method(root, series, method, stop, progress)` | 23 |
| `history_window(prepared, snapshot, now=None)` | 101 |
| `historical_trade_plan(period, settings, cheapest=None, observed_sales=None, lots=None, now=None)` | 162 |
| `chart_observations(prepared, limit=3000)` | 179 |
| `recent_activity(prepared, snapshot, now=None)` | 194 |
| `analyze(root, item, snapshot, lots, settings, stop, progress, publish=None, publish_sales=None)` | 214 |
| `finish_report(report)` | 303 |
| `forecast_summary(rows)` | 371 |

### api_credentials.py

Two EXBO profiles, encrypted by Windows for the local user's account.

| Символ | Строка |
| --- | ---: |
| `validate_profile(value)` | 8 |
| `load_profiles(root)` | 16 |
| `save_profiles(root, profiles)` | 26 |
| `install_bootstrap(root, bootstrap)` | 37 |

### app.py

AucOwner Lab: a Windows local application served only on loopback.

| Символ | Строка |
| --- | ---: |
| `State.__init__(self, root)` | 52 |
| `State.log(self, text)` | 103 |
| `State.start(self, task, *, exclusive=True)` | 109 |
| `State.catalog_allowed(self, item)` | 138 |
| `State.view(self)` | 141 |
| `State.card_results(self, region=None)` | 174 |
| `State.refresh_catalog_page(self)` | 180 |
| `State.load_catalog(self, payload)` | 193 |
| `State.verify_catalog(self, payload)` | 233 |
| `State.auction(self, settings, stop=None, background=False)` | 268 |
| `State.secondary_api(self, settings, stop=None)` | 278 |
| `State.watch_api(self, stop, budget)` | 288 |
| `State.feed_log(self, message)` | 291 |
| `State.secondary_rejected(self)` | 294 |
| `State.connect_profile(self, payload)` | 299 |
| `State.configure_fast(self, payload, start=False)` | 325 |
| `State.notify_opportunities(self, region, filters, ids=None)` | 340 |
| `State.fast_refresh_one(self, item, region, stop, *, force=False, force_history=False)` | 347 |
| `State.catalog_choices(self, group, confirmed=False)` | 394 |
| `State.trade_choices(self, group)` | 402 |
| `State.assistant_view(self, payload)` | 405 |
| `State.refresh_position_market(self, payload)` | 466 |
| `State.start_market_refresh(self, payload)` | 473 |
| `State._refresh_market_items(self, region, items)` | 512 |
| `State.start_boost(self)` | 562 |
| `State.stop_boost(self)` | 570 |
| `State.start_boost_recheck(self)` | 574 |
| `State._recheck_boost_items(self, targets)` | 591 |
| `State.market_snapshot_stale(path)` | 640 |
| `State.analysis_or_refresh(self, payload)` | 648 |
| `State.trade_analysis(self, payload)` | 660 |
| `State.trade_create(self, payload)` | 671 |
| `State.watch_add(self, payload)` | 687 |
| `State.watch_add_many(self, payload)` | 703 |
| `State.close(self)` | 719 |
| `State.auto_start(self, payload)` | 729 |
| `State.auto_priority(self, payload)` | 745 |
| `State.auto_scan_one(self, item_id, settings, stop)` | 756 |
| `State.scan(self, payload, _background=False, _stop=None)` | 763 |
| `State.deepen(self, payload)` | 826 |
| `State.refresh_analysis(self, payload, *, market_only=False, known_item=None, strict_refresh=False, channel='main', stop=None, progress=None)` | 851 |
| `State.analysis(self, payload)` | 928 |
| `State.batch_analysis(self, payload)` | 1047 |
| `State.show_report(self, payload)` | 1062 |
| `State.guard_item(self, item)` | 1083 |
| `State.explain_report(self, payload)` | 1089 |
| `normalize_cached_lots(lots)` | 1102 |
| `clamp(value, lower, upper)` | 1109 |
| `valid_region(value)` | 1116 |
| `valid_settings(payload)` | 1122 |
| `acquire_instance_lock(root)` | 1147 |
| `Handler.state(self)` | 1177 |
| `Handler.log_message(self, *_)` | 1180 |
| `Handler.authorized_host(self)` | 1183 |
| `Handler.reply(self, payload, code=200, content_type='application/json; charset=utf-8')` | 1186 |
| `Handler.do_GET(self)` | 1203 |
| `Handler._internal_error(self)` | 1211 |
| `Handler._get(self)` | 1218 |
| `Handler.do_POST(self)` | 1292 |
| `Handler._post(self)` | 1300 |
| `main()` | 1444 |

### auto_scan.py

Single-worker category loop with a deduplicated manual priority queue.

| Символ | Строка |
| --- | ---: |
| `CategoryScanner.__init__(self, scan_one, work_lock, manual_busy, defer_requests=None)` | 10 |
| `CategoryScanner.start(self, items, settings, scope, cycle_pause=15)` | 20 |
| `CategoryScanner.enqueue(self, items)` | 34 |
| `CategoryScanner.stop(self, message='Автоскан остановлен.')` | 45 |
| `CategoryScanner.shutdown(self)` | 50 |
| `CategoryScanner.progress(self, message)` | 54 |
| `CategoryScanner.requests(self, calls)` | 58 |
| `CategoryScanner.view(self)` | 61 |
| `CategoryScanner._pick(self)` | 69 |
| `CategoryScanner._run(self)` | 80 |

### catalog_liquidity.py

Comparable, bounded catalog activity estimates; never a promised sale time.

| Символ | Строка |
| --- | ---: |
| `catalog_liquidity(snapshot, lots, lots_time, total_api=None, settings=None)` | 6 |
| `liquidity_view(value, now=None)` | 45 |

### catalog_rules.py

Classify the user's supplied cosmetic IDs without changing asset paths.

| Символ | Строка |
| --- | ---: |
| `catalog_group(group)` | 7 |
| `CatalogRules.__init__(self, path=None)` | 14 |
| `CatalogRules.classify(self, index)` | 23 |

### exclusions.py

Explicit user exclusions. Acquisition method is not a universal trade flag.

| Символ | Строка |
| --- | ---: |
| `normalize_name(name)` | 8 |
| `Exclusions.__init__(self, path=None)` | 14 |
| `Exclusions.user_hidden(self, item)` | 23 |
| `Exclusions.reason(self, item)` | 26 |
| `Exclusions.blocked(self, item)` | 37 |
| `Exclusions.describe(self, items)` | 40 |

### explain_facts.py

Compact, auditable facts shared by the UI and optional AI explanation.

| Символ | Строка |
| --- | ---: |
| `money(value)` | 8 |
| `time_fact(t)` | 12 |
| `build_briefing(report, now=None)` | 22 |
| `explanation_parts(report, now=None)` | 81 |

### forecast_worker.py

One isolated forecasting method per process. Never accesses the game API.

| Символ | Строка |
| --- | ---: |
| `run(payload, method)` | 14 |

### forecasting.py

Weighted forecasts and prequential errors from real held-out observations.

| Символ | Строка |
| --- | ---: |
| `positive(x)` | 6 |
| `weights(errors)` | 10 |
| `projection(methods, horizon)` | 16 |

### game_oauth.py

Documented EXBO application OAuth, cached only in this process's memory.

| Символ | Строка |
| --- | ---: |
| `NoTokenRedirect.redirect_request(self, req, fp, code, msg, headers, newurl)` | 15 |
| `AppTokens.__init__(self)` | 21 |
| `AppTokens.clear(self)` | 26 |
| `AppTokens.get(self, client_id, secret, take_slot)` | 29 |

### inventory_boost.py

Compare recent actual sales with current buyouts, only for journal holdings.

| Символ | Строка |
| --- | ---: |
| `InventoryBoost.__init__(self, root, notify)` | 10 |
| `InventoryBoost._save(self)` | 32 |
| `InventoryBoost.configure(self, payload)` | 40 |
| `InventoryBoost.holdings(book, allowed)` | 58 |
| `InventoryBoost.candidates(self, book, allowed)` | 68 |
| `InventoryBoost.view(self, book, allowed)` | 73 |
| `InventoryBoost.assess(self, raw, now)` | 87 |
| `InventoryBoost._commit(self, before)` | 118 |
| `InventoryBoost._fields(data)` | 125 |
| `InventoryBoost.mark_validation_error(self, key, message)` | 128 |
| `InventoryBoost.revalidate(self, key, root, book, allowed, now=None)` | 136 |
| `InventoryBoost.monitor(self, root, book, allowed, now=None, ids=None)` | 167 |

### liquidity.py

Observed market turnover is not a prediction of one seller's waiting time.

| Символ | Строка |
| --- | ---: |
| `observed_turnover(period)` | 6 |

### market.py

Local-only auction client and data preparation. No trading endpoints.

| Символ | Строка |
| --- | ---: |
| `stamp()` | 47 |
| `parse_time(value)` | 51 |
| `number(value)` | 59 |
| `variant(additional)` | 67 |
| `atomic_json(path, data)` | 76 |
| `quarantine(path)` | 81 |
| `_atomic_json(path, data)` | 98 |
| `RestrictedRedirect.redirect_request(self, req, fp, code, msg, headers, newurl)` | 110 |
| `public_get(url, max_bytes=16000000)` | 117 |
| `Catalog.__init__(self, root)` | 132 |
| `Catalog.index(self, realm='ru', refresh=False)` | 139 |
| `Catalog.hydrate(self, item)` | 177 |
| `Catalog.image(self, item)` | 193 |
| `RequestGate.__init__(self, interval=2.1)` | 208 |
| `RequestGate.defer(self, seconds)` | 212 |
| `RequestGate.wait(self, stop)` | 216 |
| `Auction.__init__(self, client_id, secret, base=API_BASES[0], stop=None, budget=120)` | 231 |
| `Auction._take_slot(self)` | 246 |
| `Auction.get(self, region, item_id, kind, _base=None, _fresh=False, _auth='secret', **params)` | 256 |
| `Auction.history(self, region, item_id, days=90, pages=5, progress=None, probe_oauth=False)` | 313 |
| `Auction._history_pages(self, region, item_id, days=90, pages=5, progress=None, auth='secret')` | 340 |
| `normalize_lots(rows, now=None)` | 455 |
| `normalize_sales(rows, per_unit=False, now=None)` | 476 |
| `past_only_filter(rows, enabled)` | 497 |
| `prepare_series(snapshot, lots, settings, now=None)` | 526 |
| `summary(prepared, snapshot, settings, now=None)` | 598 |

### market_assistant.py

Read-only recommendations based on locally saved auction snapshots.

| Символ | Строка |
| --- | ---: |
| `market_snapshot(path, allowed, now)` | 17 |
| `opportunities(root, region, allowed, fee, minimum, budget, min_return, now=None)` | 59 |
| `position_advice(row, market)` | 86 |
| `positions(root, opened, allowed, now=None)` | 119 |

### market_locks.py

In-process locks shared by independent API workers writing the same market files.

| Символ | Строка |
| --- | ---: |
| `file_lock(path)` | 8 |
| `item_lock(root, region, item_id)` | 13 |
| `market_task(method)` | 16 |

### opportunity_scanner.py

Second-channel auction checks and server-side opportunity notifications.

| Символ | Строка |
| --- | ---: |
| `OpportunityScanner.__init__(self, root, work_lock, refresh, notify, watch_due, manual_busy, credential_error, inventory_candidates=None, inventory_stop=None)` | 12 |
| `OpportunityScanner.launch(self)` | 37 |
| `OpportunityScanner.configure(self, filters, region, items=None)` | 43 |
| `OpportunityScanner.start(self, items, region, filters)` | 55 |
| `OpportunityScanner.stop(self, message='Быстрый поиск остановлен. Отслеживание продолжает работать.')` | 61 |
| `OpportunityScanner.view(self)` | 65 |
| `OpportunityScanner.monitor(self, ids=None)` | 70 |
| `OpportunityScanner._run(self)` | 77 |
| `OpportunityScanner.shutdown(self)` | 136 |

### pollinations_client.py

Optional remote commentary. Market calculations and decisions stay local.

| Символ | Строка |
| --- | ---: |
| `NoRedirect.redirect_request(self, req, fp, code, msg, headers, newurl)` | 22 |
| `_crypt(data, protect)` | 31 |
| `store_key(root, key)` | 55 |
| `install_bootstrap(root, bootstrap)` | 67 |
| `valid_model(model)` | 74 |
| `commentary_input(report, explanation=None)` | 80 |
| `Pollinations.__init__(self, root)` | 126 |
| `Pollinations.settings(self)` | 130 |
| `Pollinations.status(self)` | 138 |
| `Pollinations.configure(self, payload)` | 141 |
| `Pollinations._completion(self, config, system, facts, stop)` | 147 |
| `Pollinations.choose_market(self, mode, candidates, stop)` | 170 |
| `Pollinations.explain(self, report, stop)` | 192 |

### pricing.py

Observed sale scenarios. Prices are per unit; recency weights belong to trades.  The fixed 48-hour half-life is a heuristic, not a fitted market law. Evaluation compares next-day sample medians, not fill times or attainable trading profit.

| Символ | Строка |
| --- | ---: |
| `weighted_quantile(rows, q, now)` | 13 |
| `sample(sales, now)` | 23 |
| `legacy_target(rows)` | 35 |
| `evaluate(sales, now=None)` | 45 |
| `build_pricing(sales, lots, settings, now=None)` | 70 |

### scan_results.py

Durable card summaries; price history remains in the existing market archives.

| Символ | Строка |
| --- | ---: |
| `scan_order(item)` | 15 |
| `safe_lots(rows)` | 21 |
| `ScanResults.__init__(self, root, region)` | 33 |
| `ScanResults.remember(self, item, flush=True)` | 51 |
| `ScanResults.flush(self)` | 60 |
| `ScanResults.restore(self, item)` | 66 |
| `ScanResults._migrate(self, item)` | 80 |

### sound_alerts.py

Windows audio and deduplication for saved-scan opportunities.

| Символ | Строка |
| --- | ---: |
| `SoundAlerts.__init__(self, root, filename, watch_filename=None)` | 15 |
| `SoundAlerts.status(self)` | 40 |
| `SoundAlerts._save(self)` | 45 |
| `SoundAlerts.configure(self, payload)` | 55 |
| `SoundAlerts.play(self, kind, force=False)` | 68 |
| `SoundAlerts._audio_loop(self)` | 87 |
| `SoundAlerts.close(self)` | 97 |
| `SoundAlerts.opportunities(self, result)` | 101 |

### stack_prices.py

Quantity quotes are arithmetic examples, never claims of available lots.

| Символ | Строка |
| --- | ---: |
| `supports_stacks(item, observed_amount=1)` | 5 |

### storage.py

Regional market evidence and a bounded, multiplicity-aware local history archive.

| Символ | Строка |
| --- | ---: |
| `binding_blocks_auction(item)` | 11 |
| `live_lot_evidence(rows, now=None)` | 19 |
| `MarketEvidence.__init__(self, root, region)` | 33 |
| `MarketEvidence.confirmed(self, item)` | 47 |
| `MarketEvidence.checked_recently(self, item, now=None)` | 50 |
| `MarketEvidence.observe(self, item_id, active=False, sales=False)` | 54 |
| `merge_intervals(intervals)` | 71 |
| `covered_day(day, intervals)` | 87 |
| `snapshot_interval(snapshot)` | 97 |
| `canonical_sale(row)` | 110 |
| `HistoryArchive.__init__(self, root, region, item_id)` | 119 |
| `HistoryArchive.merge(self, snapshot)` | 125 |
| `HistoryArchive._merge(self, snapshot)` | 129 |
| `HistoryArchive._absorb(stored, snapshot)` | 196 |

### timing.py

Observed time-of-day discounts, with paired within-day price comparisons.

| Символ | Строка |
| --- | ---: |
| `clock(settings)` | 9 |
| `purchase_timing(period, settings, direction='buy')` | 22 |
| `sale_timing(period, settings)` | 85 |

### trade_selection.py

Read-only buy/sell selection. All prices are estimates from saved snapshots.

| Символ | Строка |
| --- | ---: |
| `filters(payload)` | 12 |
| `matches(item, query)` | 29 |
| `ordered(rows, order)` | 34 |
| `quality(market, variant_verified)` | 41 |
| `eligible(row, f)` | 51 |
| `base_row(market, verified)` | 60 |
| `comparable_lots(market)` | 70 |
| `sale_target(median, competitor, undercut)` | 75 |
| `sale_pace(row, remaining_lots)` | 81 |
| `choose(root, region, allowed, opened, f, now=None, item_ids=None)` | 88 |

### trades.py

Local manual purchase/sale journal. No API trading or inferred sales.

| Символ | Строка |
| --- | ---: |
| `decimal_field(value, name, minimum, maximum)` | 15 |
| `parameters(payload)` | 26 |
| `balance_amount(value)` | 36 |
| `totals(position, actual=False)` | 43 |
| `TradeBook.__init__(self, root)` | 56 |
| `TradeBook._signature(self)` | 66 |
| `TradeBook._sync(self)` | 73 |
| `TradeBook._parse(data)` | 96 |
| `TradeBook._commit(self, positions, *, balances=None)` | 123 |
| `TradeBook.set_balance(self, region, value)` | 149 |
| `TradeBook._open(self, key)` | 162 |
| `TradeBook.create(self, item, region, payload)` | 170 |
| `TradeBook.update(self, key, payload)` | 184 |
| `TradeBook.clone(self, key)` | 192 |
| `TradeBook.remove(self, key, confirmed=False)` | 197 |
| `TradeBook.sell(self, key, payload)` | 205 |
| `TradeBook.view(self)` | 231 |

### watchlist.py

Explicitly started, bounded monitoring of current buyout lots. Never trades.

| Символ | Строка |
| --- | ---: |
| `limits(payload)` | 15 |
| `lot_key(row, clean)` | 41 |
| `matching_lots(rows, rule, now=None)` | 47 |
| `Watchlist.__init__(self, root, api_factory, allowed, work_lock, notifier, manual_busy=None, hidden=None)` | 68 |
| `Watchlist.key(region, item_id)` | 98 |
| `Watchlist._save(self)` | 103 |
| `Watchlist.view(self)` | 110 |
| `Watchlist.add(self, item, region, selected_variant=None, suggested_price=None)` | 120 |
| `Watchlist.add_many(self, items, region)` | 140 |
| `Watchlist.start(self, key, payload)` | 166 |
| `Watchlist.pause(self, key=None, message='Остановлено пользователем.')` | 191 |
| `Watchlist.remove(self, key)` | 200 |
| `Watchlist.refresh_policy(self, region, index)` | 206 |
| `Watchlist.shutdown(self)` | 218 |
| `Watchlist.check_due_once(self)` | 224 |
| `Watchlist._loop(self)` | 238 |
| `Watchlist.check(self, key)` | 264 |

### windows_notifications.py

Native Windows notification-area messages, using only the standard library.

| Символ | Строка |
| --- | ---: |
| `short_text(value, limit)` | 10 |
| `WindowsNotifications.__init__(self, url='http://127.0.0.1:8769/?tab=watch', sounds=None)` | 15 |
| `WindowsNotifications.status(self)` | 29 |
| `WindowsNotifications.target_url(self, sound_kind)` | 32 |
| `WindowsNotifications.notify(self, title, body, sound_kind='watch')` | 38 |
| `WindowsNotifications._deliver_pending(self, request_id, submit)` | 75 |
| `WindowsNotifications.close(self)` | 89 |
| `WindowsNotifications._run(self)` | 96 |

## Frontend-файлы

| Файл | Именованные функции |
| --- | --- |
| `web/app.js` | `toast`, `api`, `tab`, `clockSettings`, `settings`, `catalogPurchaseStock`, `sortedItems`, `visibleItems`, `renderLiquidity`, `renderAuto`, `scanCard`, `renderGroups`, `renderCards`, `supportsStackPrices`, `renderStackPrices`, `rankClass`, `itemName`, `table`, `resourcesTable`, `renderReport`, `poll`, `loadCatalog`, `openAnalysis`, `scan`, `verifyCatalog`, `wholeInput` |
| `web/chart.js` | `chartSeries`, `chartHistoryMedian`, `nearestChartPoint`, `chartPointText`, `marketHistoryKey`, `marketChartState`, `marketHistoryRows`, `loadMarketHistory`, `chartControls`, `sampleChartRows`, `renderMarketHistory`, `drawChart`, `line`, `paint`, `show`, `zoom` |
| `web/history-ui.js` | `medianValue`, `weightedPriceMedian`, `localDayKey`, `validDayKey`, `journalDayKey`, `journalSaleTime`, `dayCaption`, `historyRange`, `inHistoryRange`, `groupedHistory`, `journalHistory` |
| `web/journal-stats.js` | `calendarDayStart`, `nextCalendarDay`, `journalPeriodRange`, `journalPeriodRows`, `emptyJournalTotals`, `addJournalRow`, `journalTotals`, `journalDailyBuckets`, `journalItemLeaders`, `renderJournalLeaders` |
| `web/market-assistant.js` | `opportunityKey`, `selectionKey`, `saveMarketPrefs`, `showMarketPrefs`, `refreshItemStatus`, `renderMarketRefresh`, `startMarketRefresh`, `selectionCard`, `renderOpportunities`, `renderSelectedMarket`, `loadMarketAssistant`, `refreshMarketAssistant`, `renderFeedControls`, `renderBoost`, `setupMarketAssistant` |
| `web/personal-trades.js` | `personalTradeStats`, `personalTradesShell`, `renderPersonalTrades` |
| `web/trade-plan.js` | `tradePlan`, `marketGap`, `renderTradePlan`, `renderCurrentAssessment`, `renderSaleScenarios`, `renderFuturePrices`, `renderPurchaseTiming`, `renderBriefing`, `renderHistoryOverview` |
| `web/trades.js` | `tradeHistoryRows`, `renderTradeCapital`, `renderTradeProfit`, `tradeRoi`, `searchPurchases`, `orderedPurchases`, `purchaseCard`, `renderTradeBook`, `loadTradeChoices`, `renderTradeChoices`, `tradePayload`, `tradePreview`, `openTradeDialog`, `setupTrades` |
| `web/watch.js` | `bulkWatch`, `renderWatchChoices`, `loadWatchChoices`, `watchImage`, `watchAnalysisButton`, `addWatch`, `renderWatch`, `setupWatch` |
