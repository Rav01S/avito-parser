from bs4 import BeautifulSoup
import json
import os
import sys
import time
import random
import re
import socket
import traceback
import threading
import queue
import requests
from datetime import datetime
from urllib.parse import urlparse, urlunparse, parse_qsl, urlencode

from DrissionPage import ChromiumPage, ChromiumOptions
from llama_cpp import Llama
from colorama import init, Fore, Style

# Lock для того, чтобы принты из разных потоков не смешивались
print_lock = threading.Lock()
# Глобальный счетчик
total_processed = 0

# Инициализация цветов для консоли
init(autoreset=True)

# Подключаем библиотеку для таймера ввода (работает на Windows)
if sys.platform == 'win32':
    import msvcrt

# --- КОНСТАНТЫ ---
SETTINGS_FILE = "saved_searches.json"
CONFIG_FILE = "config.json"
RESULTS_DIR = "results"
DEFAULT_MODEL_PATH = "qwen2.5-3b-instruct-q4_k_m.gguf"

# Блокировка для безопасной записи в файл из разных потоков
file_lock = threading.Lock()
global_block_event = threading.Event()
global_block_event.set() # Изначально открыто (разрешено)

# ==========================================
#             УТИЛИТЫ И НАСТРОЙКИ
# ==========================================

def clear_console():
    os.system('cls' if os.name == 'nt' else 'clear')

def print_header(text):
    print(f"\n{Fore.CYAN}{Style.BRIGHT}{'='*50}")
    print(f"{Fore.CYAN}{Style.BRIGHT} {text.center(48)}")
    print(f"{Fore.CYAN}{Style.BRIGHT}{'='*50}\n")

def sanitize_filename(name):
    return re.sub(r'[\\/*?:"<>|]', "", name).strip()

def get_free_port():
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(("", 0))
        return s.getsockname()[1]

def load_config():
    if os.path.exists(CONFIG_FILE):
        with open(CONFIG_FILE, "r", encoding="utf-8") as f:
            return json.load(f)
    return {}

def save_config(config):
    with open(CONFIG_FILE, "w", encoding="utf-8") as f:
        json.dump(config, f, ensure_ascii=False, indent=4)

def setup_settings():
    config = load_config()
    print_header("НАСТРОЙКИ ПРИЛОЖЕНИЯ")
    
    path = input(f"1. Путь до браузера (.exe) [Enter - Edge]: ").strip()
    config["browser_path"] = path if path else r'C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe'
    
    user_data = input("2. Путь до профиля браузера (для куки/прокси) [Enter - пропустить]: ").strip()
    if user_data:
        config["user_data_path"] = user_data
    elif "user_data_path" in config:
        del config["user_data_path"]

    model_path = input(f"3. Путь до модели ИИ (.gguf)[Enter - {DEFAULT_MODEL_PATH}]: ").strip()
    config["model_path"] = model_path if model_path else DEFAULT_MODEL_PATH

    save_config(config)
    print(f"\n{Fore.GREEN}✅ Настройки успешно сохранены!")
    time.sleep(2)
    return config

def load_saved_searches():
    if not os.path.exists(SETTINGS_FILE): return {}
    with open(SETTINGS_FILE, "r", encoding="utf-8") as f:
        try: return json.load(f)
        except: return {}

def save_search_settings(searches):
    with open(SETTINGS_FILE, "w", encoding="utf-8") as f:
        json.dump(searches, f, ensure_ascii=False, indent=4)

def ask_captcha_solved(timeout=10):
    print(f"\n{Fore.YELLOW}⏳ У вас есть {timeout} секунд на решение капчи в браузере.")
    print(f"{Fore.YELLOW}👉 КАК ТОЛЬКО РЕШИТЕ, НАЖМИТЕ [ENTER] В ЭТОМ ОКНЕ...")
    
    if sys.platform == 'win32':
        start_time = time.time()
        while time.time() - start_time < timeout:
            if msvcrt.kbhit():
                char = msvcrt.getch()
                if char in (b'\r', b'\n'):
                    while msvcrt.kbhit(): msvcrt.getch()
                    return True
            time.sleep(0.1)
        return False
    else:
        time.sleep(timeout)
        return False

# ==========================================
#    ПОТОКОБЕЗОПАСНЫЕ ФУНКЦИИ ДЛЯ ФАЙЛОВ
# ==========================================

def add_to_json_threadsafe(json_file, category, item):
    """Поток 1: Безопасно добавляет товар в JSON"""
    with file_lock:
        data = {}
        if os.path.exists(json_file):
            try:
                with open(json_file, "r", encoding="utf-8") as f:
                    data = json.load(f)
            except: pass
        if category not in data: data[category] = []
        data[category].append(item)
        with open(json_file, "w", encoding="utf-8") as f:
            json.dump(data, f, ensure_ascii=False, indent=4)

def remove_from_json_threadsafe(json_file, category, item_id):
    """Поток 2: Безопасно удаляет товар из JSON (если забронирован)"""
    with file_lock:
        if not os.path.exists(json_file): return
        try:
            with open(json_file, "r", encoding="utf-8") as f:
                data = json.load(f)
            
            if category in data:
                # Фильтруем, оставляем только те, у которых id не равен item_id
                data[category] = [i for i in data[category] if i["id"] != item_id]
            
            with open(json_file, "w", encoding="utf-8") as f:
                json.dump(data, f, ensure_ascii=False, indent=4)
        except Exception as e:
            print(f"Ошибка при удалении из JSON: {e}")

def archive_item_threadsafe(json_file, archive_file, category, item_id):
    """Поток 2: Переносит товар из основного JSON в архивный JSON"""
    with file_lock:
        if not os.path.exists(json_file): return
        
        try:
            with open(json_file, "r", encoding="utf-8") as f:
                data = json.load(f)
            
            target_item = None
            if category in data:
                # Находим товар
                items_list = data[category]
                for i, item in enumerate(items_list):
                    if item["id"] == item_id:
                        target_item = items_list.pop(i)
                        break
            
            if target_item:
                # Сохраняем обратно основной список
                with open(json_file, "w", encoding="utf-8") as f:
                    json.dump(data, f, ensure_ascii=False, indent=4)
                
                # Добавляем в архив
                archive_data = {}
                if os.path.exists(archive_file):
                    with open(archive_file, "r", encoding="utf-8") as f:
                        try: archive_data = json.load(f)
                        except: pass
                
                if category not in archive_data: archive_data[category] = []
                target_item["date_archived"] = datetime.now().strftime("%Y-%m-%d %H:%M")
                archive_data[category].append(target_item)
                
                with open(archive_file, "w", encoding="utf-8") as f:
                    json.dump(archive_data, f, ensure_ascii=False, indent=4)
                    
        except Exception as e:
            print(f"Ошибка при архивации: {e}")

# ==========================================
#          ПОТОК 2: ФОНОВАЯ ПРОВЕРКА
# ==========================================

def check_proxy_health(proxy_url):
    try:
        proxies = {"http": proxy_url, "https": proxy_url}
        headers = {'User-Agent': 'Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36'}
        # Проверяем не Google, а сам Авито, чтобы видеть, пропускает ли нас прокси до цели
        response = requests.get("https://www.avito.ru/robots.txt", proxies=proxies, headers=headers, timeout=10)
        return response.status_code == 200
    except Exception as e:
        print(f"{Fore.RED}❌ Прокси ошибка: {e}")
        return False

def background_api_checker(thread_id, check_queue, stop_event, json_file, archive_file, db_file, page):
    global total_processed
    
    while not stop_event.is_set() or not check_queue.empty():
        if not global_block_event.is_set():
            time.sleep(10)
            continue
            
        try:
            task = check_queue.get(timeout=1)
        except queue.Empty:
            continue
        
        item_id = task['id']
        category = task['category']
        
        js_code = f"""
        return fetch('https://www.avito.ru/web/1/delivery/conditions/{item_id}/buyer', {{
            method: 'POST',
            headers: {{'X-Requested-With': 'XMLHttpRequest'}}
        }})
        .then(res => {{
            if (res.status === 429) return "429_CODE";
            return res.json().then(data => {{
                if (data.hasOwnProperty('too-many-requests')) return "429_CODE";
                return data.reserved;
            }});
        }})
        .catch(() => false);
        """
        
        try:
            # JS выполняет запрос и возвращает либо true/false, либо "429_CODE"
            result = page.run_js(js_code) # (используйте тот js_code, что выше)
            
            if result == "429_CODE":
                with print_lock:
                    if global_block_event.is_set(): # Если еще не заблокированы
                        global_block_event.clear() # Блокируем всех
                        print(f"\n{Fore.RED}⚠️ АВИТО ВЫДАЛ БЛОКИРОВКУ (429)! Ждем 300 секунд...")
                        
                        # Ждем 5 минут
                        time.sleep(300) 
                        
                        global_block_event.set() # Разблокируем всех
                        print(f"\n{Fore.GREEN}✅ Блокировка снята. Продолжаем работу.")
                
                # Возвращаем задачу в очередь, чтобы не потерять
                check_queue.put(task)
                continue

            # Если всё ок
            is_reserved = result
            with print_lock:
                total_processed += 1
                remaining = check_queue.qsize()
                
                if is_reserved:
                    print(f"\n{Fore.RED}[Поток {thread_id}] 📦 ЗАБРОНИРОВАНО: {item_id}")
                    archive_item_threadsafe(json_file, archive_file, category, item_id)
                else:
                    print(f"{Fore.CYAN}[Поток {thread_id}] Проверено: {total_processed} | В очереди: {remaining}    ", end="\r")
            
            with file_lock:
                with open(db_file, "a", encoding="utf-8") as f: 
                    f.write(f"{item_id}\n")
                    
        except Exception:
            pass
            
        check_queue.task_done()
        time.sleep(random.uniform(2.0, 4.0)) # Чуть увеличили паузу для безопасности


# ==========================================
#         ПОТОК 1: ОСНОВНОЙ ПАРСЕР (БЫСТРЫЙ)
# ==========================================

def check_avito(search_name, search_data, browser_config, clear_seen=False):
    search_url = search_data.get("url")
    required_word = search_data.get("required_word", "")
    keywords = search_data.get("keywords", [])

    folder_name = sanitize_filename(search_name)
    search_dir = os.path.join(RESULTS_DIR, folder_name)
    os.makedirs(search_dir, exist_ok=True)
    
    db_file = os.path.join(search_dir, "seen_ids.txt")
    json_file = os.path.join(search_dir, "data_for_ai.json")
    archive_file = os.path.join(search_dir, "archive.json")

    if clear_seen and os.path.exists(db_file):
        open(db_file, 'w').close()
        print(f"{Fore.YELLOW}🧹 Кэш просмотренных объявлений очищен.")

    co = ChromiumOptions()
    if "browser_path" not in browser_config: browser_config = setup_settings()
    co.set_browser_path(browser_config["browser_path"])
    if "user_data_path" in browser_config: co.set_user_data_path(browser_config["user_data_path"])
    co.set_local_port(get_free_port())

    try:
        page = ChromiumPage(co)
    except Exception as e:
        print(f"\n{Fore.RED}❌ Ошибка запуска браузера! {e}")
        return

    seen_ids = set()
    if os.path.exists(db_file):
        with open(db_file, "r", encoding="utf-8") as f:
            seen_ids = set(line.strip() for line in f)

    print_header(f"ПАРСИНГ: {search_name}")
    page.get(search_url)

    # --- ЗАПУСК ФОНОВОГО ПОТОКА ---
    check_queue = queue.Queue()
    stop_event = threading.Event()
    
    # Запускаем ДВА потока проверки
    num_worker_threads = 2
    workers = []
    for i in range(num_worker_threads):
        t = threading.Thread(
            target=background_api_checker,
            args=(i + 1, check_queue, stop_event, json_file, archive_file, db_file, page),
            daemon=True
        )
        t.start()
        workers.append(t)

    current_page = 1

    ids_seen_in_session = set()

    global total_processed
    total_processed = 0
    
    try:
        while not stop_event.is_set():
            print(f"\n{Fore.CYAN}--- СТРАНИЦА {current_page} ---")
            
            # Проверка на капчу
            if "Доступ ограничен" in page.html or "Нажмите на кнопку" in page.html:
                if not ask_captcha_solved(timeout=20): break
                page.refresh()
                time.sleep(5)

            try: page.wait.ele_displayed('@data-marker=item', timeout=10)
            except: break
                
            page.scroll.to_bottom()
            time.sleep(2)
            
            soup = BeautifulSoup(page.html, 'lxml')
            items = soup.find_all('div', {'data-marker': 'item'})
            
            found_new = 0
            for item in items:
                item_id = item.get('data-item-id')
                ids_seen_in_session.add(item_id)
                if not item_id or item_id in seen_ids: continue

                link_tag = item.find('a', {'data-marker': 'item-title'})
                if not link_tag: continue
                
                title = link_tag.get_text(strip=True)
                url = "https://www.avito.ru" + link_tag.get('href', '')
                price = item.find('meta', {'itemprop': 'price'}).get('content', '0') if item.find('meta', {'itemprop': 'price'}) else "0"
                
                # Описание
                bottom_block = item.find('div', class_='iva-item-bottomBlock-VewGa')
                description = bottom_block.find('p', class_='styles-module-root-PY1ie').get_text(strip=True) if bottom_block and bottom_block.find('p', class_='styles-module-root-PY1ie') else "Описание отсутствует"

                if required_word and required_word.lower() not in title.lower(): continue
                
                matched_category = "Общие"
                if keywords:
                    for k in sorted(keywords, key=len, reverse=True):
                        if k.lower() in title.lower(): matched_category = k; break

                res_item = {
                    "id": item_id, "title": title.title(), "price": int(price), 
                    "description": description, "url": url, "date_found": datetime.now().strftime("%Y-%m-%d %H:%M")
                }

                add_to_json_threadsafe(json_file, matched_category, res_item)
                check_queue.put({"id": item_id, "category": matched_category})
                seen_ids.add(item_id)
                found_new += 1
                print(f"{Fore.GREEN}➕ Добавлен: {title[:30]}... (очередь: {check_queue.qsize()})")
            
            # Пагинация
            next_btn = page.ele('css:a[data-marker="pagination-button/nextPage"]')
            if next_btn:
                try:
                    page.run_js("arguments[0].click();", next_btn)
                    current_page += 1
                    time.sleep(random.uniform(5, 8))
                except: break
            else: break

    except KeyboardInterrupt:
        print(f"\n{Fore.YELLOW}Остановка по Ctrl+C...")
        stop_event.set()
    
             
    # 2. В конце парсинга, после выхода из цикла страниц:
    print(f"\n{Fore.YELLOW}🧹 Проверка актуальности базы...")
    finalize_session_items(json_file, archive_file, ids_seen_in_session)

    # Ожидание завершения проверки
    print(f"\n{Fore.YELLOW}⏳ Ожидание завершения 2-х потоков проверки...")
    check_queue.join()
    stop_event.set()
    
    for t in workers:
        t.join()
        
    page.quit()
    

# ==========================================
#         ФУНКЦИЯ ФИНАЛИЗАЦИИ
# ==========================================

def finalize_session_items(json_file, archive_file, ids_seen_in_session):
    with file_lock:
        with open(json_file, "r", encoding="utf-8") as f:
            data = json.load(f)
        
        # Загружаем архив
        archive_data = {}
        if os.path.exists(archive_file):
            with open(archive_file, "r", encoding="utf-8") as f:
                try: archive_data = json.load(f)
                except: pass
        
        moved_count = 0
        for category in list(data.keys()):
            items_to_keep = []
            for item in data[category]:
                # Если ID товара НЕ БЫЛ В ЭТОЙ СЕССИИ, он продан/удален
                if item["id"] not in ids_seen_in_session:
                    # Переносим в архив
                    if category not in archive_data: archive_data[category] = []
                    item["date_archived"] = datetime.now().strftime("%Y-%m-%d %H:%M")
                    archive_data[category].append(item)
                    moved_count += 1
                else:
                    items_to_keep.append(item)
            data[category] = items_to_keep
        
        # Сохраняем обновленные файлы
        with open(json_file, "w", encoding="utf-8") as f:
            json.dump(data, f, ensure_ascii=False, indent=4)
            
        with open(archive_file, "w", encoding="utf-8") as f:
            json.dump(archive_data, f, ensure_ascii=False, indent=4)
            
    if moved_count > 0:
        print(f"{Fore.RED}📦 {moved_count} товаров не были найдены в выдаче и отправлены в архив.")
    else:
        print(f"{Fore.GREEN}✅ Все товары из базы актуальны.")

# ==========================================
#             ЛОГИКА АНАЛИЗАТОРА (ИИ)
# ==========================================

def analyze_data(search_name, config):
    print_header(f"ИИ АНАЛИЗ: {search_name}")
    model_path = config.get("model_path", DEFAULT_MODEL_PATH)
    folder_name = sanitize_filename(search_name)
    json_path = os.path.join(RESULTS_DIR, folder_name, "data_for_ai.json")

    if not os.path.exists(model_path):
        print(f"{Fore.RED}❌ Модель ИИ не найдена по пути: {model_path}")
        input("\nНажмите Enter...")
        return

    if not os.path.exists(json_path):
        print(f"{Fore.RED}❌ Файл с данными не найден: {json_path}. Сначала запустите парсер.")
        input("\nНажмите Enter...")
        return

    print(f"{Fore.YELLOW}⏳ Загрузка модели ИИ (это может занять время)...")
    try:
        llm = Llama(model_path=model_path, n_gpu_layers=-1, n_ctx=8000, verbose=False)
    except Exception as e:
        print(f"{Fore.RED}❌ Ошибка загрузки модели: {e}")
        input("\nНажмите Enter...")
        return

    with open(json_path, "r", encoding="utf-8") as f:
        try: data = json.load(f)
        except: data = {}
    
    if not data:
        print(f"{Fore.YELLOW}⚠️ Данных для анализа пока нет.")
        input("\nНажмите Enter...")
        return

    prompt_data = json.dumps({k: v[-5:] for k, v in data.items()}, ensure_ascii=False)
    prompt = f"""Ниже список товаров с Авито в формате JSON.
    Твоя задача: выбрать 10 самых выгодных предложения по цене/качеству. Внимательно читай описания товаров.
    Данные: {prompt_data}
    Ответь коротко и по делу: название, цена и почему это выгодно, ссылка (пиши полностью)."""

    print(f"{Fore.CYAN}🧠 Нейросеть анализирует предложения...\n")
    try:
        output_stream = llm(
            f"<|im_start|>user\n{prompt}<|im_end|>\n<|im_start|>assistant\n",
            max_tokens=3000, 
            stop=["<|im_end|>"],
            stream=True 
        )
        
        print(f"{Fore.GREEN}--- РЕКОМЕНДАЦИЯ ИИ ---")
        full_response = ""
        for chunk in output_stream:
            token = chunk['choices'][0]['text']
            print(token, end='', flush=True)
            full_response += token
        print() 

    except Exception as e:
        print(f"{Fore.RED}❌ Ошибка при генерации ответа: {e}")

    input(f"\n{Fore.CYAN}Нажмите Enter для возврата...")


def sync_ids_from_json(search_name):
    folder_name = sanitize_filename(search_name)
    json_path = os.path.join(RESULTS_DIR, folder_name, "data_for_ai.json")
    db_path = os.path.join(RESULTS_DIR, folder_name, "seen_ids.txt")

    if not os.path.exists(json_path): return

    with open(json_path, "r", encoding="utf-8") as f: data = json.load(f)
    
    all_ids = set()
    for category in data:
        for item in data[category]:
            if "id" in item: all_ids.add(str(item["id"]))
    
    os.makedirs(os.path.dirname(db_path), exist_ok=True)
    with open(db_path, "w", encoding="utf-8") as f:
        for item_id in all_ids: f.write(f"{item_id}\n")
            
    print(f"{Fore.GREEN}✅ Успешно синхронизировано {len(all_ids)} ID в файл {db_path}")
    input("\nНажмите Enter...")


# ==========================================
#             СИСТЕМА МЕНЮ (ОСТАЛАСЬ БЕЗ ИЗМЕНЕНИЙ)
# ==========================================

def search_actions_menu(search_name, search_data, browser_config, searches):
    while True:
        clear_console()
        print_header(f"УПРАВЛЕНИЕ: {search_name}")
        print("1. ▶️  Запустить парсер (Учитывать уже просмотренные)")
        print("2. 🔄 Запустить парсер (ОЧИСТИТЬ просмотренные)")
        print("3. 🧠 Проанализировать с ИИ лучшие варианты")
        print("4. 🛠️  Синхронизировать ID из JSON")
        print("5. 🗑️  Удалить этот поиск")
        print("0. 🔙 Назад")
        
        choice = input(f"\n{Fore.CYAN}Выберите действие: {Style.RESET_ALL}").strip()
        
        if choice == "1": check_avito(search_name, search_data, browser_config, clear_seen=False)
        elif choice == "2": check_avito(search_name, search_data, browser_config, clear_seen=True)
        elif choice == "3": analyze_data(search_name, browser_config)
        elif choice == "4": sync_ids_from_json(search_name)
        elif choice == "5":
            conf = input(f"{Fore.RED}Уверены, что хотите удалить '{search_name}'? (y/n): ").lower()
            if conf == 'y':
                del searches[search_name]
                save_search_settings(searches)
                break
        elif choice == "0": break

def main():
    browser_config = load_config() if os.path.exists(CONFIG_FILE) else setup_settings()
    searches = load_saved_searches()
    
    while True:
        clear_console()
        print_header("AVITO AI PARSER | ГЛАВНОЕ МЕНЮ")
        print("1. ➕ Создать новый поиск")
        print("2. 📁 Сохраненные поиски")
        print("3. ⚙️  Настройки (Браузер / ИИ)")
        print("4. ❌ Выход")
        
        choice = input(f"\n{Fore.CYAN}Выберите действие: {Style.RESET_ALL}").strip()
        
        if choice == "1":
            clear_console()
            print_header("СОЗДАНИЕ НОВОГО ПОИСКА")
            base_url = input("Вставь базовую ссылку с Avito: ").strip()
            if not base_url: continue
            
            query = input("Поисковый запрос [Enter - пропустить]: ").strip()
            pmin = input("Цена ОТ [Enter - пропустить]: ").strip()
            pmax = input("Цена ДО [Enter - пропустить]: ").strip()

            parsed = urlparse(base_url)
            params = dict(parse_qsl(parsed.query))
            if query: params['q'] = query
            if pmin:  params['pmin'] = pmin
            if pmax:  params['pmax'] = pmax
            final_url = urlunparse((parsed.scheme, parsed.netloc, parsed.path, parsed.params, urlencode(params), parsed.fragment))

            parts = [query] if query else ["search"]
            if pmin and pmax: parts.append(f"{pmin}-{pmax}")
            elif pmin: parts.append(f"от_{pmin}")
            elif pmax: parts.append(f"до_{pmax}")
            auto_name = "_".join(parts)
            
            search_name = input(f"Назови этот поиск [Enter - '{auto_name}']: ").strip() or auto_name
            req_word = input("ОБЯЗАТЕЛЬНОЕ слово в названии [Enter - пропустить]: ").strip()
            
            kw_input = input("Слова-фильтры для сортировки через запятую [Enter - пропустить]: ").strip()
            keywords =[k.strip() for k in kw_input.split(",")] if kw_input else []
            
            searches[search_name] = {"url": final_url, "required_word": req_word, "keywords": keywords}
            save_search_settings(searches)
            
            print(f"\n{Fore.GREEN}✅ Поиск успешно сохранен!")
            time.sleep(1)
            search_actions_menu(search_name, searches[search_name], browser_config, searches)
            
        elif choice == "2":
            while True:
                clear_console()
                if not searches:
                    print(f"{Fore.YELLOW}⚠️ У вас пока нет сохраненных поисков.")
                    input("\nНажмите Enter...")
                    break
                
                print_header("СОХРАНЕННЫЕ ПОИСКИ")
                names = list(searches.keys())
                for i, name in enumerate(names, 1): print(f"{i}. 📁 {name}")
                print("0. 🔙 Назад")

                try:
                    s_choice = int(input(f"\n{Fore.CYAN}Введите номер: {Style.RESET_ALL}"))
                    if s_choice == 0: break
                    elif 1 <= s_choice <= len(names):
                        selected_name = names[s_choice - 1]
                        search_actions_menu(selected_name, searches[selected_name], browser_config, searches)
                except ValueError: pass
                
        elif choice == "3": browser_config = setup_settings()
        elif choice == "4": break

if __name__ == "__main__":
    try: main()
    except KeyboardInterrupt: print(f"\n{Fore.YELLOW}Принудительное завершение программы.")
    except Exception as e:
        traceback.print_exc()
        input("\nНажмите Enter, чтобы закрыть...")