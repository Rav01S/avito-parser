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

# Блокировка для безопасной записи в файл из разных потоков
file_lock = threading.Lock()
global_block_event = threading.Event()
global_block_event.set() 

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

    save_config(config)
    print(f"\n{Fore.GREEN}✅ Настройки успешно сохранены!")
    time.sleep(1)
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

def archive_item_threadsafe(json_file, archive_file, category, item_id):
    with file_lock:
        if not os.path.exists(json_file): return
        try:
            with open(json_file, "r", encoding="utf-8") as f:
                data = json.load(f)
            target_item = None
            if category in data:
                items_list = data[category]
                for i, item in enumerate(items_list):
                    if item["id"] == item_id:
                        target_item = items_list.pop(i)
                        break
            if target_item:
                with open(json_file, "w", encoding="utf-8") as f:
                    json.dump(data, f, ensure_ascii=False, indent=4)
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
#          ФОНОВАЯ ПРОВЕРКА (API)
# ==========================================

def background_api_checker(thread_id, check_queue, stop_event, json_file, archive_file, db_file, page):
    global total_processed
    while not stop_event.is_set() or not check_queue.empty():
        if not global_block_event.is_set():
            time.sleep(5)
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
            result = page.run_js(js_code)
            if result == "429_CODE":
                with print_lock:
                    if global_block_event.is_set():
                        global_block_event.clear()
                        print(f"\n{Fore.RED}⚠️ БЛОКИРОВКА (429)! Пауза 5 мин...")
                        time.sleep(300) 
                        global_block_event.set()
                check_queue.put(task)
                continue

            is_reserved = result
            with print_lock:
                total_processed += 1
                if is_reserved:
                    print(f"\n{Fore.RED}[Поток {thread_id}] 📦 ЗАБРОНИРОВАНО: {item_id}")
                    archive_item_threadsafe(json_file, archive_file, category, item_id)
                else:
                    print(f"{Fore.CYAN}[Поток {thread_id}] Проверено: {total_processed} | Очередь: {check_queue.qsize()}    ", end="\r")
            
            with file_lock:
                with open(db_file, "a", encoding="utf-8") as f: 
                    f.write(f"{item_id}\n")
        except: pass
        check_queue.task_done()
        time.sleep(random.uniform(2.0, 4.0))

# ==========================================
#         ОСНОВНОЙ ПАРСЕР
# ==========================================

def check_avito(search_name, search_data, browser_config, clear_seen=False):
    search_url = search_data.get("url")
    required_word = search_data.get("required_word", "")
    keywords = search_data.get("keywords", [])

    folder_name = sanitize_filename(search_name)
    search_dir = os.path.join(RESULTS_DIR, folder_name)
    os.makedirs(search_dir, exist_ok=True)
    
    db_file = os.path.join(search_dir, "seen_ids.txt")
    json_file = os.path.join(search_dir, "data.json")
    archive_file = os.path.join(search_dir, "archive.json")

    if clear_seen and os.path.exists(db_file):
        open(db_file, 'w').close()
        print(f"{Fore.YELLOW}🧹 Кэш очищен.")

    co = ChromiumOptions()
    if "browser_path" not in browser_config: browser_config = setup_settings()
    co.set_browser_path(browser_config["browser_path"])
    if "user_data_path" in browser_config: co.set_user_data_path(browser_config["user_data_path"])
    co.set_local_port(get_free_port())

    try:
        page = ChromiumPage(co)
    except Exception as e:
        print(f"\n{Fore.RED}❌ Ошибка браузера: {e}")
        return

    seen_ids = set()
    if os.path.exists(db_file):
        with open(db_file, "r", encoding="utf-8") as f:
            seen_ids = set(line.strip() for line in f)

    print_header(f"ПАРСИНГ: {search_name}")
    page.get(search_url)

    check_queue = queue.Queue()
    stop_event = threading.Event()
    
    workers = []
    for i in range(2):
        t = threading.Thread(target=background_api_checker, args=(i + 1, check_queue, stop_event, json_file, archive_file, db_file, page), daemon=True)
        t.start()
        workers.append(t)

    current_page = 1
    ids_seen_in_session = set()
    global total_processed
    total_processed = 0
    
    try:
        while not stop_event.is_set():
            print(f"\n{Fore.CYAN}--- СТРАНИЦА {current_page} ---")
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
            
            for item in items:
                item_id = item.get('data-item-id')
                ids_seen_in_session.add(item_id)
                if not item_id or item_id in seen_ids: continue

                link_tag = item.find('a', {'data-marker': 'item-title'})
                if not link_tag: continue
                
                title = link_tag.get_text(strip=True)
                url = "https://www.avito.ru" + link_tag.get('href', '')
                price = item.find('meta', {'itemprop': 'price'}).get('content', '0') if item.find('meta', {'itemprop': 'price'}) else "0"
                
                if required_word and required_word.lower() not in title.lower(): continue
                
                matched_category = "Общие"
                for k in sorted(keywords, key=len, reverse=True):
                    if k.lower() in title.lower(): matched_category = k; break

                res_item = {"id": item_id, "title": title, "price": int(price), "url": url, "date_found": datetime.now().strftime("%Y-%m-%d %H:%M")}
                add_to_json_threadsafe(json_file, matched_category, res_item)
                check_queue.put({"id": item_id, "category": matched_category})
                seen_ids.add(item_id)
                print(f"{Fore.GREEN}➕ Добавлен: {title[:35]}...")
            
            next_btn = page.ele('css:a[data-marker="pagination-button/nextPage"]')
            if next_btn:
                page.run_js("arguments[0].click();", next_btn)
                current_page += 1
                time.sleep(random.uniform(4, 6))
            else: break
    except KeyboardInterrupt: pass

    print(f"\n{Fore.YELLOW}🧹 Синхронизация базы...")
    finalize_session_items(json_file, archive_file, ids_seen_in_session)
    check_queue.join()
    stop_event.set()
    page.quit()

def finalize_session_items(json_file, archive_file, ids_seen_in_session):
    with file_lock:
        if not os.path.exists(json_file): return
        with open(json_file, "r", encoding="utf-8") as f: data = json.load(f)
        archive_data = {}
        if os.path.exists(archive_file):
            with open(archive_file, "r", encoding="utf-8") as f:
                try: archive_data = json.load(f)
                except: pass
        moved_count = 0
        for category in list(data.keys()):
            items_to_keep = []
            for item in data[category]:
                if item["id"] not in ids_seen_in_session:
                    if category not in archive_data: archive_data[category] = []
                    item["date_archived"] = datetime.now().strftime("%Y-%m-%d %H:%M")
                    archive_data[category].append(item)
                    moved_count += 1
                else: items_to_keep.append(item)
            data[category] = items_to_keep
        with open(json_file, "w", encoding="utf-8") as f: json.dump(data, f, ensure_ascii=False, indent=4)
        with open(archive_file, "w", encoding="utf-8") as f: json.dump(archive_data, f, ensure_ascii=False, indent=4)
    if moved_count > 0: print(f"{Fore.RED}📦 {moved_count} объявлений ушли в архив (проданы).")

# ==========================================
#             ГЛАВНОЕ МЕНЮ
# ==========================================

def search_actions_menu(search_name, search_data, browser_config, searches):
    while True:
        clear_console()
        print_header(f"УПРАВЛЕНИЕ: {search_name}")
        print("1. ▶️  Запустить парсер")
        print("2. 🔄 Сбросить кэш и запустить заново")
        print("3. 🗑️  Удалить этот поиск")
        print("0. 🔙 Назад")
        choice = input(f"\n{Fore.CYAN}Выберите действие: ").strip()
        if choice == "1": check_avito(search_name, search_data, browser_config, False)
        elif choice == "2": check_avito(search_name, search_data, browser_config, True)
        elif choice == "3":
            if input(f"Удалить '{search_name}'? (y/n): ").lower() == 'y':
                del searches[search_name]
                save_search_settings(searches)
                break
        elif choice == "0": break

def main():
    browser_config = load_config() if os.path.exists(CONFIG_FILE) else setup_settings()
    searches = load_saved_searches()
    while True:
        clear_console()
        print_header("AVITO PARSER LIGHT")
        print("1. ➕ Создать новый поиск")
        print("2. 📁 Мои поиски")
        print("3. ⚙️  Настройки браузера")
        print("4. ❌ Выход")
        choice = input(f"\n{Fore.CYAN}Меню: ").strip()
        if choice == "1":
            url = input("Ссылка с Avito: ").strip()
            if not url: continue
            name = input("Название поиска: ").strip() or "New Search"
            req = input("Обязательное слово: ").strip()
            kw = input("Ключевые слова для папок (через запятую): ").strip()
            searches[name] = {"url": url, "required_word": req, "keywords": [k.strip() for k in kw.split(",")] if kw else []}
            save_search_settings(searches)
            search_actions_menu(name, searches[name], browser_config, searches)
        elif choice == "2":
            names = list(searches.keys())
            if not names: continue
            for i, n in enumerate(names, 1): print(f"{i}. {n}")
            try:
                idx = int(input("Номер: ")) - 1
                if 0 <= idx < len(names): search_actions_menu(names[idx], searches[names[idx]], browser_config, searches)
            except: pass
        elif choice == "3": browser_config = setup_settings()
        elif choice == "4": break

if __name__ == "__main__":
    main()