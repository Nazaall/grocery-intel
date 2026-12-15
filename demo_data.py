"""Fill prices_demo.db with FAKE sample data so you can try the dashboard.
   python demo_data.py && DEMO=1 streamlit run dashboard.py"""
import datetime as dt, os, random
from pathlib import Path
os.environ['DEMO'] = '1'
import db
random.seed(1)
DB = Path(__file__).parent / "prices_demo.db"
DB.unlink(missing_ok=True)
items = [("Dairy","Almarai Fresh Milk Full Fat 1L",0.45),("Dairy","Nadec Laban 1L",0.40),("Water","Aquafina Water 1.5L",0.10),
 ("Bakery","Arabic Bread 6 pcs",0.15),("Snacks","Lays Salt Chips 165g",0.75),("Snacks","Pringles Original 165g",1.10),
 ("Chocolate","Galaxy Smooth Milk 90g",0.55),("Personal Care","Dove Shampoo 400ml",1.60),("Household","Fairy Dish Liquid 1L",0.95),
 ("Rice","Tilda Basmati Rice 5kg",4.20),("Fruits & Veg","Bananas 1kg",0.45),("Beverages","Red Bull 250ml",0.55)]
markup = {"Dairy":1.05,"Water":1.2,"Bakery":1.3,"Snacks":1.45,"Chocolate":1.5,"Personal Care":1.5,"Household":1.35,
          "Rice":1.03,"Fruits & Veg":1.6,"Beverages":1.4}
rows = []
for d in range(21):
    day = (dt.date.today()-dt.timedelta(days=20-d)).isoformat()
    for pf, adj in (("Fiz",1.0),("Talabat Mart",0.97),("Circle",1.04)):
        for i,(cat,name,cost) in enumerate(items):
            reg = round(cost*markup[cat]*adj*random.uniform(.98,1.02),3); price, old = reg, None
            if (pf=="Talabat Mart" and cat in("Dairy","Water")) or (random.random()<.2 and (d//5+i)%3==0):
                old, price = reg, round(reg*random.uniform(.7,.9),3)
            rows.append(dict(zip(db.COLS, (day,pf,pf.lower(),str(i),name,None,cat,cat,
                price,old,round((old-price)/old*100,1) if old else 0,1,None,"",day))))
db.save_prices(rows); print("wrote", DB)
