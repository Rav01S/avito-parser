import json
import os
import sys
import time
import random
import re
import socket
import traceback
from datetime import datetime
from urllib.parse import urlparse, urlunparse, parse_qsl, urlencode

from DrissionPage import ChromiumPage, ChromiumOptions
from llama_cpp import Llama
from colorama import init, Fore, Style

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
    
    # Настройка браузера
    path = input(f"1. Путь до браузера (.exe) [Enter - Edge]: ").strip()
    config["browser_path"] = path if path else r'C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe'
    
    user_data = input("2. Путь до профиля браузера (для куки/прокси) [Enter - пропустить]: ").strip()
    if user_data:
        config["user_data_path"] = user_data
    elif "user_data_path" in config:
        del config["user_data_path"]

    # Настройка ИИ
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


# ==========================================
#             ЛОГИКА ПАРСЕРА
# ==========================================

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

def check_avito(search_name, search_data, browser_config, clear_seen=False):
    search_url = search_data.get("url")
    required_word = search_data.get("required_word", "")
    keywords = search_data.get("keywords",[])

    folder_name = sanitize_filename(search_name)
    search_dir = os.path.join(RESULTS_DIR, folder_name)
    os.makedirs(search_dir, exist_ok=True)
    
    db_file = os.path.join(search_dir, "seen_ids.txt")
    json_file = os.path.join(search_dir, "data_for_ai.json")

    # Очистка просмотренных, если запрошено
    if clear_seen and os.path.exists(db_file):
        open(db_file, 'w').close()
        print(f"{Fore.YELLOW}🧹 Кэш просмотренных объявлений очищен.")

    co = ChromiumOptions()
    if "browser_path" not in browser_config:
        browser_config = setup_settings()

    co.set_browser_path(browser_config["browser_path"])
    if "user_data_path" in browser_config:
        co.set_user_data_path(browser_config["user_data_path"])
    co.set_local_port(get_free_port())

    try:
        page = ChromiumPage(co)
    except Exception as e:
        print(f"\n{Fore.RED}❌ Ошибка запуска браузера! Убедись, что путь к браузеру правильный и он закрыт.")
        print(f"Детали: {e}")
        input("\nНажмите Enter...")
        return

    seen_ids = set()
    if os.path.exists(db_file):
        with open(db_file, "r", encoding="utf-8") as f:
            seen_ids = set(line.strip() for line in f)

    print_header(f"ПАРСИНГ: {search_name}")
    print(f"📂 Сохранение в: {search_dir}")
    print(f"🔍 Пропускаем: {len(seen_ids)} уже просмотренных")
    
    page.get(search_url)
    current_page = 1
    
    while True:
        print(f"\n{Fore.CYAN}--- СТРАНИЦА {current_page} ---")
        time.sleep(2)
        
        # ПРОВЕРКА НА БАН ПО IP / КАПЧУ
        if "Доступ ограничен: проблема с IP" in page.html or "Нажмите на кнопку" in page.html:
            print(f"\n{Fore.RED}🛑 АВИТО ВЫДАЛ КАПЧУ ИЛИ ЗАБЛОКИРОВАЛ IP!")
            if not ask_captcha_solved(timeout=20):
                print(f"{Fore.RED}⏳ Время вышло. Выход.")
                break 
            else:
                print(f"{Fore.GREEN}🔄 Отлично! Обновляем страницу...")
                time.sleep(5)
                if "Доступ ограничен" in page.html: page.refresh(); time.sleep(3)
                continue 

        try: page.wait.ele_displayed('@data-marker=item', timeout=10)
        except:
            if "Доступ ограничен" in page.html: continue 
            print(f"{Fore.YELLOW}⚠️ Объявления не найдены или страница не прогрузилась.")
            break
            
        page.scroll.to_bottom()
        time.sleep(2)
        
        items = page.eles('@data-marker=item')
        found_new = 0
        
        for item in items:
            try:
                raw_id = item.attr('data-item-id')
                if not raw_id: continue
                item_id = str(raw_id).strip()
                if item_id in seen_ids: continue

                link_ele = item.ele('tag:a@data-marker=item-title')
                raw_href = link_ele.attr('href')
                
                # ИСПРАВЛЕНИЕ ССЫЛКИ: проверяем, есть ли уже домен в строке
                if raw_href.startswith('http'):
                    url = raw_href
                else:
                    url = "https://www.avito.ru" + raw_href

                title = link_ele.attr('title').strip()
                
                # ДОБАВЛЕНИЕ ОПИСАНИЯ: пытаемся найти текст объявления в превью
                # Обычно это селектор @data-marker=item-description или просто поиск по тегу
                try:
                    description = item.ele('@data-marker=item-description').text.strip()
                except:
                    description = "Описание не найдено в превью"

                price_meta = item.ele('tag:meta@itemprop=price')
                price = price_meta.attr('content') if price_meta else "0"

                # Фильтр обязательного слова
                if required_word and required_word.lower() not in title.lower(): 
                    continue
                
                # Категоризация
                matched_category = "Общие"
                if keywords:
                    sorted_keywords = sorted(keywords, key=len, reverse=True)
                    for k in sorted_keywords:
                        if k.lower() in title.lower():
                            matched_category = k
                            break

                print(f"📡 ID {item_id}: проверка...", end=" ", flush=True)
                is_reserved = check_reserved_via_js(page, item_id)
                time.sleep(2) 

                if is_reserved:
                    print(f"{Fore.RED}РЕЗЕРВ")
                    with open(db_file, "a", encoding="utf-8") as f: f.write(f"{item_id}\n")
                    seen_ids.add(item_id)
                    continue
                
                print(f"{Fore.GREEN}✅ [{matched_category}]")

                res_item = {
                    "id": item_id, 
                    "title": title.title(),
                    "price": int(price) if price.isdigit() else price,
                    "description": description, # НОВОЕ ПОЛЕ
                    "url": url, 
                    "date_found": datetime.now().strftime("%Y-%m-%d %H:%M")
                }

                # Сохранение в JSON
                data = {}
                if os.path.exists(json_file):
                    with open(json_file, "r", encoding="utf-8") as f:
                        try: data = json.load(f)
                        except: pass
                if matched_category not in data: data[matched_category] =[]
                data[matched_category].append(res_item)
                with open(json_file, "w", encoding="utf-8") as f:
                    json.dump(data, f, ensure_ascii=False, indent=4)

                with open(db_file, "a", encoding="utf-8") as f: f.write(f"{item_id}\n")
                seen_ids.add(item_id)
                found_new += 1

            except Exception:
                continue
        
        print(f"Итог страницы {current_page}: {Fore.GREEN}{found_new} новых добавлено.")
        next_btn = page.ele('@data-marker=pagination-button/nextPage')
        if next_btn:
            next_btn.click()
            current_page += 1
            time.sleep(random.uniform(5, 8))
        else: 
            print("🏁 Последняя страница обработана.")
            break

    page.quit()
    print(f"\n{Fore.GREEN}✅ Работа завершена. Результаты в папке: '{search_dir}'")
    input("\nНажмите Enter для возврата в меню...")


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
        # verbose=False чтобы не засорять консоль логами C++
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
        # 1. Увеличиваем max_tokens до 2000
        # 2. Добавляем stream=True для красивого вывода
        output_stream = llm(
            f"<|im_start|>user\n{prompt}<|im_end|>\n<|im_start|>assistant\n",
            max_tokens=3000, 
            stop=["<|im_end|>"],
            stream=True  # Включаем потоковую печать
        )
        
        print(f"{Fore.GREEN}--- РЕКОМЕНДАЦИЯ ИИ ---")
        full_response = ""
        for chunk in output_stream:
            token = chunk['choices'][0]['text']
            print(token, end='', flush=True)
            full_response += token
        print() # Перенос строки после завершения

    except Exception as e:
        print(f"{Fore.RED}❌ Ошибка при генерации ответа: {e}")

    input(f"\n{Fore.CYAN}Нажмите Enter для возврата...")


# ==========================================
#             УТИЛИТЫ ДЛЯ БД (ID)
# ==========================================

def sync_ids_from_json(search_name):
    folder_name = sanitize_filename(search_name)
    json_path = os.path.join(RESULTS_DIR, folder_name, "data_for_ai.json")
    db_path = os.path.join(RESULTS_DIR, folder_name, "seen_ids.txt")

    if not os.path.exists(json_path):
        print(f"{Fore.RED}❌ Файл {json_path} не найден.")
        input("\nНажмите Enter...")
        return

    with open(json_path, "r", encoding="utf-8") as f:
        data = json.load(f)
    
    all_ids = set()
    for category in data:
        for item in data[category]:
            if "id" in item:
                all_ids.add(str(item["id"]))
    
    os.makedirs(os.path.dirname(db_path), exist_ok=True)
    with open(db_path, "w", encoding="utf-8") as f:
        for item_id in all_ids:
            f.write(f"{item_id}\n")
            
    print(f"{Fore.GREEN}✅ Успешно синхронизировано {len(all_ids)} ID в файл {db_path}")
    input("\nНажмите Enter...")


# ==========================================
#             СИСТЕМА МЕНЮ
# ==========================================

def search_actions_menu(search_name, search_data, browser_config, searches):
    while True:
        clear_console()
        print_header(f"УПРАВЛЕНИЕ: {search_name}")
        print("1. ▶️  Запустить парсер (Учитывать уже просмотренные)")
        print("2. 🔄 Запустить парсер (ОЧИСТИТЬ просмотренные)")
        print("3. 🧠 Проанализировать с ИИ лучшие варианты")
        print("4. 🛠️  Синхронизировать ID из JSON в просмотренные")
        print("5. 🗑️  Удалить этот поиск")
        print("0. 🔙 Назад")
        
        choice = input(f"\n{Fore.CYAN}Выберите действие: {Style.RESET_ALL}").strip()
        
        if choice == "1":
            check_avito(search_name, search_data, browser_config, clear_seen=False)
        elif choice == "2":
            check_avito(search_name, search_data, browser_config, clear_seen=True)
        elif choice == "3":
            analyze_data(search_name, browser_config)
        elif choice == "4":
            sync_ids_from_json(search_name)
        elif choice == "5":
            conf = input(f"{Fore.RED}Уверены, что хотите удалить '{search_name}'? (y/n): ").lower()
            if conf == 'y':
                del searches[search_name]
                save_search_settings(searches)
                print(f"{Fore.GREEN}Удалено.")
                time.sleep(1)
                break
        elif choice == "0":
            break

def main():
    if not os.path.exists(CONFIG_FILE):
        browser_config = setup_settings()
    else:
        browser_config = load_config()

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

            # Сборка URL
            parsed = urlparse(base_url)
            params = dict(parse_qsl(parsed.query))
            if query: params['q'] = query
            if pmin:  params['pmin'] = pmin
            if pmax:  params['pmax'] = pmax
            final_url = urlunparse((parsed.scheme, parsed.netloc, parsed.path, parsed.params, urlencode(params), parsed.fragment))

            # Автоназвание
            parts = [query] if query else ["search"]
            if pmin and pmax: parts.append(f"{pmin}-{pmax}")
            elif pmin: parts.append(f"от_{pmin}")
            elif pmax: parts.append(f"до_{pmax}")
            auto_name = "_".join(parts)
            
            search_name = input(f"Назови этот поиск [Enter - '{auto_name}']: ").strip() or auto_name
            req_word = input("ОБЯЗАТЕЛЬНОЕ слово в названии [Enter - пропустить]: ").strip()
            
            kw_input = input("Слова-фильтры для сортировки через запятую (остальное уйдет в 'Общие') [Enter - пропустить]: ").strip()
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
                for i, name in enumerate(names, 1):
                    print(f"{i}. 📁 {name}")
                print("0. 🔙 Назад")

                try:
                    s_choice = int(input(f"\n{Fore.CYAN}Введите номер: {Style.RESET_ALL}"))
                    if s_choice == 0:
                        break
                    elif 1 <= s_choice <= len(names):
                        selected_name = names[s_choice - 1]
                        search_actions_menu(selected_name, searches[selected_name], browser_config, searches)
                except ValueError:
                    pass
                
        elif choice == "3":
            browser_config = setup_settings()
            
        elif choice == "4": 
            clear_console()
            print(f"{Fore.GREEN}До свидания! 👋")
            break

if __name__ == "__main__":
    try:
        main()
    except KeyboardInterrupt:
        print(f"\n{Fore.YELLOW}Принудительное завершение программы.")
    except Exception as e:
        print(f"\n{Fore.RED}❌ ПРОИЗОШЛА КРИТИЧЕСКАЯ ОШИБКА:")
        traceback.print_exc()
        input("\nНажмите Enter, чтобы закрыть окно...")