import csv
import json
import sqlite3
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from mvp.importers import records
from mvp.normalize import canonical, normalize
from mvp.store import connect, initialize, ingest, merge, profile, search
from mvp.worker import import_file

def fake_dni(n):
    return f"{n:08d}" + "TRWAGMYFPDXBNJZSQVHLCKE"[n % 23]

def fake_iban():
    bban = "99990000000000000000"
    check = 98 - int(bban + "142800") % 97
    return f"ES{check:02d}{bban}"

class MVPTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.conn = connect(self.root / "clients.sqlite3")
        initialize(self.conn)

    def tearDown(self):
        self.conn.close()
        self.tmp.cleanup()

    def add(self, **row):
        with self.conn:
            return ingest(self.conn, normalize(row))

    def test_normalization(self):
        result = normalize({"Nombre":"Álex", "Apellido":"Prueba", "Apellido1":"Ficticio",
                            "phone":"+1 (202) 555-0100", "correo":["A@EXAMPLE.TEST","a@example.test","b@example.test"],
                            "DNI":fake_dni(12), "IBAN":fake_iban(), "ip":"2001:0db8::1",
                            "pais":"ES","password":"ignore"}, banks={"9999":"Banco de prueba"})
        self.assertEqual(list(result["nombre_completo"].values()), ["Álex Prueba Ficticio"])
        self.assertEqual(list(result["apellido_1"].values()), ["Ficticio"])
        self.assertEqual(len(result["correo"]), 2)
        self.assertIn("+12025550100", result["telefono"])
        self.assertIn("2001:db8::1", result["ip"])
        self.assertIn("banco de prueba", result["banco"])
        self.assertNotIn("password", result)
        self.assertIsNone(canonical("dni", "12345678A"))
        self.assertIsNone(canonical("iban", "ES0000000000000000000000"))
        self.assertIsNone(canonical("ip", "999.1.1.1"))

    def test_multiple_values_and_search(self):
        self.assertEqual(self.add(full_name="Álex Prueba", dni=fake_dni(12),
                                  email="one@example.test", phone="+12025550100"), "created")
        self.assertEqual(self.add(nombre_completo="Alex Prueba", dni=fake_dni(12),
                                  correo="two@example.test", telefono="+12025550101", iban=fake_iban()), "matched")
        self.assertEqual(self.add(dni=fake_dni(12), email="one@example.test"), "matched")
        p = search(self.conn, "Prueba")["results"][0]
        self.assertEqual(p["correo"], ["one@example.test","two@example.test"])
        self.assertEqual(p["telefono"], ["+12025550100","+12025550101"])
        self.assertEqual(search(self.conn, "+1 202 555 0101")["results"][0]["id"], p["id"])
        self.assertEqual(search(self.conn, fake_iban())["results"][0]["id"], p["id"])

    def test_avoid_false_merge(self):
        self.add(full_name="Persona Uno", phone="+12025550100", ip="192.0.2.1",
                 dni=fake_dni(12), address="Calle de prueba")
        self.assertEqual(self.add(full_name="Persona Dos", phone="+12025550100",
                                  dni=fake_dni(13), ip="192.0.2.1", address="Calle de prueba"), "created")
        self.assertEqual(self.add(full_name="Persona Uno", ip="192.0.2.1"), "created")
        self.assertEqual(self.add(ip="192.0.2.1", country="ES"), "skipped")
        self.assertEqual(len(search(self.conn, "+12025550100")["results"]),2)
        with self.conn, self.assertRaises(ValueError):
            merge(self.conn, 1, 2)
        with self.conn:
            result = merge(self.conn, 1, 3)
        self.assertEqual(result["id"], 1)
        self.assertIsNone(profile(self.conn, 3))

    def test_corroborated_match(self):
        self.add(full_name="Caso Ficticio", email="test@example.test")
        self.assertEqual(self.add(full_name="Caso Ficticio", email="test@example.test",
                                  phone="+12025550100"), "matched")
        self.assertEqual(self.add(email="test@example.test", phone="+12025550100"), "matched")

    def test_formats(self):
        rows = [{"full_name":"Persona Ficticia", "dni":fake_dni(12)}]
        csvfile = self.root / "example.csv"
        csvfile.write_text("full_name;dni\nPersona Ficticia;"+fake_dni(12)+"\n")
        jsonfile = self.root / "example.json"
        jsonfile.write_text(json.dumps(rows))
        jsonlfile = self.root / "example.jsonl"
        jsonlfile.write_text(json.dumps(rows[0])+"\n")
        sqlfile = self.root / "example.sql"
        sqlfile.write_text("CREATE TABLE clients (full_name TEXT, dni TEXT);\n"
                           "INSERT INTO clients (full_name,dni) VALUES ('Persona Ficticia','"+fake_dni(12)+"');")
        dbfile = self.root / "example.db"
        db = sqlite3.connect(dbfile)
        db.execute("CREATE TABLE clients(full_name TEXT,dni TEXT)")
        db.execute("INSERT INTO clients VALUES(?,?)", tuple(rows[0].values()))
        db.commit()
        db.close()
        for path in [csvfile,jsonfile,jsonlfile,sqlfile,dbfile]:
            with self.subTest(path=path.suffix):
                self.assertEqual(list(records(path)), rows)
                self.assertEqual(import_file(self.conn,path)["status"],"done")
        self.assertEqual(len(search(self.conn, fake_dni(12))["results"]),1)
        self.assertEqual(import_file(self.conn,csvfile)["processed"],1)

    def test_headerless_mapping_and_sql_literal(self):
        path=self.root/"data.txt";path.write_text("Persona;uno@example.test\n")
        self.assertEqual(list(records(path,{"header":False,"columns":["full_name","email"],"delimiter":";"}))[0]["email"],"uno@example.test")
        path=self.root/"data.sql"
        path.write_text("INSERT INTO t (full_name,email) VALUES ('Test O''Brien; Demo','uno@example.test'), ('Otro','dos@example.test');")
        result=list(records(path))
        self.assertEqual(result[0]["full_name"],"Test O'Brien; Demo")
        self.assertEqual(len(result),2)

    def test_key_value_text(self):
        path=self.root/"labelled.txt"
        path.write_text(
            "First Name: Persona, Last Name: Sintética, City: Ejemplo, "
            "Phone Number: +1 (202) 555-0100, IBAN Number: "+fake_iban()+", "
            "Bank Name: Banco Ficticio, S.A.\n"
            "First Name: Otra, Last Name: Persona, Phone Number: +12025550101, "
            "Phone Number: +12025550102, Email: other@example.test\n",
            encoding="utf-8")
        # Simulate a previous failed import, then retry with the new reader.
        with patch("mvp.worker.records", side_effect=ValueError("old parser")):
            self.assertEqual(import_file(self.conn,path)["status"],"failed")
        result=import_file(self.conn,path)
        self.assertEqual(result["status"],"done")
        self.assertEqual(result["processed"],2)
        p=search(self.conn,"+12025550100")["results"][0]
        self.assertEqual(p["nombre_completo"],["Persona Sintética"])
        self.assertEqual(p["iban"],[fake_iban()])
        self.assertEqual(p["banco"],["Banco Ficticio, S.A."])
        self.assertNotIn("city",p)
        p2=search(self.conn,"other@example.test")["results"][0]
        self.assertEqual(p2["telefono"],["+12025550101","+12025550102"])

    def test_key_value_specific_safe_error(self):
        path=self.root/"bad.txt"
        path.write_text("First Name: Ejemplo, Last Name: Prueba\n"
                        "not-a-labelled-record private@example.test\n")
        result=import_file(self.conn,path)
        self.assertEqual(result["status"],"failed")
        self.assertIn("clave: valor",result["error"])
        self.assertNotIn("private@example.test",result["error"])

    def test_resume_and_ignore_duplicate_file(self):
        path=self.root/"data.csv"
        path.write_text("full_name,dni\n" + "\n".join(f"Ficticio {i},{fake_dni(i)}" for i in range(10)))
        with patch("mvp.worker.BATCH",2), patch("mvp.worker.records", side_effect=lambda *a: self.interrupted(path)):
            result=import_file(self.conn,path)
        self.assertEqual(result["status"],"failed")
        self.assertEqual(result["processed"],4)
        result=import_file(self.conn,path)
        self.assertEqual(result["status"],"done")
        self.assertEqual(result["processed"],10)
        self.assertEqual(self.conn.execute("SELECT COUNT(*) FROM clients").fetchone()[0],10)
        import_file(self.conn,path)
        self.assertEqual(self.conn.execute("SELECT COUNT(*) FROM clients").fetchone()[0],10)

    @staticmethod
    def interrupted(path):
        for i,row in enumerate(records(path)):
            if i==5: raise ValueError("simulated failure")
            yield row

    def test_pagination(self):
        for i in range(35):
            self.add(full_name=f"Prueba {i}", dni=fake_dni(i))
        first=search(self.conn,"Prueba")
        self.assertEqual(len(first["results"]),30)
        second=search(self.conn,"Prueba",after=first["next"])
        self.assertEqual(len(second["results"]),5)
        self.assertIsNone(second["next"])

if __name__ == "__main__":
    unittest.main()
