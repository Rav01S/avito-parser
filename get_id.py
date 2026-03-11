import json
import os

# Имя твоего файла
JSON_FILE = "results/Ryzen 5_5000-8000/data_for_ai.json" # Замени на нужный путь
DB_FILE = "results/Ryzen 5_5000-8000/seen_ids.txt"       # Куда сохранить ID

def extract_ids_from_json(json_path, db_path):
    if not os.path.exists(json_path):
        print(f"❌ Файл {json_path} не найден.")
        return

    with open(json_path, "r", encoding="utf-8") as f:
        data = json.load(f)
    
    all_ids = set()
    
    # Проходим по всем категориям (Общие, Ryzen 5 5600 и т.д.)
    for category in data:
        for item in data[category]:
            if "id" in item:
                all_ids.add(str(item["id"]))
    
    # Записываем в файл
    with open(db_path, "w", encoding="utf-8") as f:
        for item_id in all_ids:
            f.write(f"{item_id}\n")
            
    print(f"✅ Успешно извлечено {len(all_ids)} ID в файл {db_path}")

if __name__ == "__main__":
    extract_ids_from_json(JSON_FILE, DB_FILE)