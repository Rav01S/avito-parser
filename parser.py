from DrissionPage import ChromiumPage, ChromiumOptions
from urllib.parse import urlparse, urlunparse, parse_qsl, urlencode
import time
import random
import os
import sys
import json
import re
import socket
import traceback
from datetime import datetime

# Подключаем библиотеку для таймера ввода (работает на Windows)
if sys.platform == 'win32':
    import msvcrt

SETTINGS_FILE = "saved_searches.json"
CONFIG_FILE = "config.json"
RESULTS_DIR = "results"

def sanitize_filename(name):
    return re.sub(r'[\\/*?:"<>|]', "", name).strip()

def get_free_port():
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(("", 0))
        return s.getsockname()[1]

def ask_captcha_solved(timeout=10):
    """Ждет нажатия Enter в течение timeout секунд. Возвращает True, если нажато."""
    print(f"\n⏳ У вас есть {timeout} секунд на решение капчи в браузере.")
    print("👉 КАК ТОЛЬКО РЕШИТЕ, НАЖМИТЕ [ENTER] В ЭТОМ ОКНЕ...")
    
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

# --- РАБОТА С КОНФИГОМ (Браузер) ---
def load_config():
    if os.path.exists(CONFIG_FILE):
        with open(CONFIG_FILE, "r", encoding="utf-8") as f:
            return json.load(f)
    return {}

def save_config(config):
    with open(CONFIG_FILE, "w", encoding="utf-8") as f:
        json.dump(config, f, ensure_ascii=False, indent=4)

def setup_browser_config():
    config = load_config()
    if "browser_path" not in config:
        print("\n⚙️ НАСТРОЙКА БРАУЗЕРА (Один раз)")
        path = input("Введи путь до .exe файла браузера (или нажми Enter для стандартного Edge): ").strip()
        if not path:
            path = r'C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe'
        
        config["browser_path"] = path
        print("\nХочешь использовать свой ОСНОВНОЙ профиль с расширениями (прокси, куки)?")
        user_data = input("Путь до профиля (или Enter): ").strip()
        if user_data:
            config["user_data_path"] = user_data
            
        save_config(config)
        print("✅ Настройки браузера сохранены!\n")
    return config

# --- РАБОТА С СОХРАНЕНИЯМИ ПОИСКА ---
def load_saved_searches():
    if not os.path.exists(SETTINGS_FILE): return {}
    with open(SETTINGS_FILE, "r", encoding="utf-8") as f:
        try: return json.load(f)
        except: return {}

def save_search_settings(searches):
    with open(SETTINGS_FILE, "w", encoding="utf-8") as f:
        json.dump(searches, f, ensure_ascii=False, indent=4)

def get_seen_ids(db_file):
    if not os.path.exists(db_file): return set()
    with open(db_file, "r", encoding="utf-8") as f: 
        return set(line.strip() for line in f)

def save_id(db_file, item_id):
    with open(db_file, "a", encoding="utf-8") as f: 
        f.write(f"{item_id}\n")

def check_reserved_via_js(page, item_id):
    api_url = f"https://www.avito.ru/web/1/delivery/conditions/{item_id}/buyer"
    script = f"""
    return fetch('{api_url}', {{ method: 'POST' }})
        .then(res => res.json())
        .then(data => data.reserved)
        .catch(() => false);
    """
    try: return page.run_js(script)
    except: return False

def save_to_json(json_file, new_item, category):
    data = {}
    if os.path.exists(json_file):
        with open(json_file, "r", encoding="utf-8") as f:
            try: data = json.load(f)
            except: data = {}

    if category not in data: data[category] = []
    data[category].append(new_item)

    with open(json_file, "w", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False, indent=4)

def build_avito_url(base_url, query, pmin, pmax):
    parsed = urlparse(base_url)
    params = dict(parse_qsl(parsed.query))
    if query: params['q'] = query
    if pmin:  params['pmin'] = pmin
    if pmax:  params['pmax'] = pmax
    new_query = urlencode(params)
    return urlunparse((parsed.scheme, parsed.netloc, parsed.path, parsed.params, new_query, parsed.fragment))

def generate_folder_name(query, pmin, pmax):
    parts =[]
    if query: parts.append(query)
    else: parts.append("search")
    if pmin and pmax: parts.append(f"{pmin}-{pmax}")
    elif pmin: parts.append(f"от_{pmin}")
    elif pmax: parts.append(f"до_{pmax}")
    return "_".join(parts)

# --- ГЛАВНАЯ ФУНКЦИЯ ПАРСИНГА ---
def check_avito(search_name, search_url, required_word, keywords, browser_config):
    folder_name = sanitize_filename(search_name)
    search_dir = os.path.join(RESULTS_DIR, folder_name)
    os.makedirs(search_dir, exist_ok=True)
    
    db_file = os.path.join(search_dir, "seen_ids.txt")
    json_file = os.path.join(search_dir, "data_for_ai.json")

    co = ChromiumOptions()
    co.set_browser_path(browser_config["browser_path"])
    
    if "user_data_path" in browser_config:
        co.set_user_data_path(browser_config["user_data_path"])
        
    co.set_local_port(get_free_port())

    try:
        page = ChromiumPage(co)
    except Exception as e:
        print("\n❌ Ошибка запуска браузера! Убедись, что путь к браузеру правильный и он закрыт.")
        print(f"Детали: {e}")
        return

    seen_ids = get_seen_ids(db_file)
    print(f"\n🚀 Мониторинг '{search_name}' запущен.")
    print(f"📂 Сохранение в: {search_dir}")
    print(f"🔍 Пропускаем: {len(seen_ids)}")
    
    page.get(search_url)
    current_page = 1
    
    while True:
        print(f"\n--- СТРАНИЦА {current_page} ---")
        time.sleep(2)
        
        # 🛡️ ПРОВЕРКА НА БАН ПО IP / КАПЧУ
        if "Доступ ограничен: проблема с IP" in page.html or "Нажмите на кнопку" in page.html:
            print("\n" + "🛑"*20)
            print("🛑 АВИТО ЗАБЛОКИРОВАЛ IP-АДРЕС ИЛИ ВЫДАЛ КАПЧУ!")
            
            if not ask_captcha_solved(timeout=20):
                print("\n⏳ Время вышло. Вы не нажали Enter. Скрипт закрывает браузер.")
                break 
            else:
                print("\n🔄 Отлично! Обновляем страницу и продолжаем работу...")
                time.sleep(5)
                if "Доступ ограничен" in page.html:
                    page.refresh()
                    time.sleep(3)
                continue 

        try: 
            page.wait.ele_displayed('@data-marker=item', timeout=10)
        except:
            if "Доступ ограничен" in page.html:
                continue 
            print("⚠️ Объявления не найдены или страница не прогрузилась.")
            break
            
        page.scroll.to_bottom()
        time.sleep(2)
        
        items = page.eles('@data-marker=item')
        found_new = 0
        
        for item in items:
            try:
                raw_id = item.attr('data-item-id')
                if not raw_id: 
                    continue
                
                item_id = str(raw_id).strip() # Жестко чистим от невидимых символов
                
                if item_id in seen_ids: 
                    continue

                link_ele = item.ele('tag:a@data-marker=item-title')
                title = link_ele.attr('title').strip()
                url = "https://www.avito.ru" + link_ele.attr('href')
                
                price_meta = item.ele('tag:meta@itemprop=price')
                price = price_meta.attr('content') if price_meta else "0"

                # 1. Фильтр по ОБЯЗАТЕЛЬНОМУ слову (оставляем)
                if required_word and required_word.lower() not in title.lower(): 
                    continue
                
                # 2. Определение категории
                matched_category = "Общие" # По умолчанию всё летит сюда
                if keywords:
                    # Сортируем ключи по длине, чтобы "Ryzen 5 5600X" проверялся раньше "5600"
                    sorted_keywords = sorted(keywords, key=len, reverse=True)
                    for k in sorted_keywords:
                        if k.lower() in title.lower():
                            matched_category = k # Если слово найдено, меняем категорию
                            break

                print(f"📡 ID {item_id}: проверка API...", end=" ", flush=True)
                is_reserved = check_reserved_via_js(page, item_id)
                time.sleep(3) 

                if is_reserved:
                    print("🛑 РЕЗЕРВ")
                    save_id(db_file, item_id); seen_ids.add(item_id)
                    continue
                
                print(f"✅ [{matched_category}]")

                res_item = {
                    "id": item_id, 
                    "title": title.title(),
                    "price": int(price) if price.isdigit() else price,
                    "url": url, 
                    "date_found": datetime.now().strftime("%Y-%m-%d %H:%M")
                }

                save_to_json(json_file, res_item, matched_category)
                save_id(db_file, item_id); seen_ids.add(item_id)
                found_new += 1

            except Exception:
                continue
        
        print(f"Итог страницы {current_page}: {found_new} новых добавлено.")
        next_btn = page.ele('@data-marker=pagination-button/nextPage')
        if next_btn:
            next_btn.click()
            current_page += 1
            time.sleep(random.uniform(5, 8))
        else: 
            print("🏁 Последняя страница обработана.")
            break

    page.quit()
    print(f"✅ Готово. Результаты в папке: '{search_dir}'")

def main():
    browser_config = setup_browser_config()
    searches = load_saved_searches()
    
    while True:
        print("\n" + "="*45)
        print(" 🤖 Парсер Avito (Многопоточный + Настройки)")
        print("="*45)
        print("1. ➕ Создать новый поиск")
        print("2. 📁 Использовать сохраненный поиск")
        print("3. ⚙️ Сбросить настройки браузера (изменить путь)")
        print("4. ❌ Выход")
        
        choice = input("Выберите действие (1/2/3/4): ").strip()
        
        if choice == "1":
            print("\n--- ГЕНЕРАЦИЯ ПОИСКА ---")
            base_url = input("Вставь базовую ссылку: ").strip()
            if not base_url: continue
            
            query = input("Поисковый запрос [Оставь пустым, если не нужно]: ").strip()
            pmin = input("Цена ОТ [Оставь пустым, если не нужно]: ").strip()
            pmax = input("Цена ДО [Оставь пустым, если не нужно]: ").strip()

            final_url = build_avito_url(base_url, query, pmin, pmax)
            auto_name = generate_folder_name(query, pmin, pmax)
            search_name = input(f"Назови этот поиск (Enter для авто-названия '{auto_name}'): ").strip() or auto_name
            req_word = input("ОБЯЗАТЕЛЬНОЕ слово в названии[Оставь пустым, если не нужно]: ").strip()
            
            # Ввод ключевых слов для сортировки (строго по ним)
            kw_input = input("Слова-фильтры для сортировки (через запятую) [Оставь пустым, если не нужно]: ").strip()
            keywords =[k.strip() for k in kw_input.split(",")] if kw_input else[]
            
            searches[search_name] = {"url": final_url, "required_word": req_word, "keywords": keywords}
            save_search_settings(searches)
            
            print(f"\n✅ Сгенерирована ссылка: {final_url}")
            check_avito(search_name, final_url, req_word, keywords, browser_config)
            break
            
        elif choice == "2":
            if not searches:
                print("⚠️ У вас пока нет сохраненных поисков.")
                continue
            print("\nСохраненные поиски:")
            names = list(searches.keys())
            for i, name in enumerate(names, 1): print(f"{i}. 📁 {name}")
            try:
                s_choice = int(input("\nВведите номер: "))
                if 1 <= s_choice <= len(names):
                    s_data = searches[names[s_choice - 1]]
                    check_avito(names[s_choice - 1], s_data["url"], s_data["required_word"], s_data["keywords"], browser_config)
                    break
            except ValueError:
                print("⚠️ Введите корректный номер.")
                
        elif choice == "3":
            if os.path.exists(CONFIG_FILE): os.remove(CONFIG_FILE)
            print("✅ Настройки браузера сброшены. При следующем поиске скрипт спросит их заново.")
            browser_config = setup_browser_config()
            
        elif choice == "4": 
            print("Выход...")
            break

if __name__ == "__main__":
    try:
        main()
    except Exception as e:
        print("\n❌ ПРОИЗОШЛА КРИТИЧЕСКАЯ ОШИБКА:")
        traceback.print_exc()
        input("\nНажмите Enter, чтобы закрыть окно...")