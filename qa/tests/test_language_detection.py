"""
Tests for record language: codes the databases give, RSP's own detection
when they give none, and the EC11 rule that uses both.

A Vietnamese record from OpenAlex ("vi") lost its language because RSP knew
only eight codes, and the detector then called it English because the text
held a few English words ("Rule of Two", "Top 10 for LLM").
"""
import app as rsp_app

VIETNAMESE = ("Bài báo này đề xuất một khung đánh giá an toàn cho các hệ thống trí tuệ nhân tạo tác tử, "
              "dựa trên các tiêu chuẩn NIST và OWASP Top 10 for LLM Applications. Chúng tôi mô tả chuỗi bảo "
              "đảm gồm tám bước, từ mối đe dọa đến kiểm soát, kiểm thử, bằng chứng và giám sát liên tục, "
              "tương thích với Rule of Two của Meta.")
RUSSIAN = ("В статье рассматривается применение больших языковых моделей для сертификации программного "
           "обеспечения в авиации и описываются результаты эксперимента.")
UKRAINIAN = "У статті розглянуто використання великих мовних моделей для сертифікації програмного забезпечення."
GREEK = ("Η παρούσα εργασία εξετάζει τη χρήση μεγάλων γλωσσικών μοντέλων για την πιστοποίηση λογισμικού "
         "σε κρίσιμα συστήματα ασφαλείας.")
POLISH = ("Celem pracy jest analiza wykorzystania dużych modeli językowych w procesie certyfikacji "
          "oprogramowania krytycznego dla bezpieczeństwa. Autorzy przedstawiają przegląd literatury oraz "
          "wyniki badania przeprowadzonego w przedsiębiorstwie lotniczym, w którym zastosowano model do "
          "generowania dokumentacji zgodności z normą DO-178C i oceniono jakość otrzymanych artefaktów.")
ENGLISH = ("This paper presents an approach for generating assurance cases with large language models. "
           "We evaluate the approach on two case studies from the automotive domain and show that the "
           "generated arguments are accepted by experts in most of the cases.")
ENGLISH_WITH_SYMBOLS = ("We study the effect of the α and β parameters on the stability of the controller "
                        "and show that the method is robust for values of α in the range of interest for "
                        "safety-critical systems developed by Nguyễn Văn Thắng and colleagues.")


def test_language_codes_from_databases_are_kept():
    norm = rsp_app._normalize_language
    assert norm("vi") == "vi" and norm("VI") == "vi"
    assert norm("ko-KR") == "ko" and norm("pt-BR") == "pt" and norm("en; fr") == "en"
    assert norm("Vietnamese") == "vi" and norm("eng") == "en" and norm("English") == "en"
    assert norm("und") == "" and norm("xx") == "" and norm("") == ""
    docs = [{"title": "ACI-OS Security Assurance Framework", "abstract": VIETNAMESE, "language": "vi"}]
    rsp_app._enrich_docs_language(docs)
    assert docs[0]["language"] == "vi" and docs[0]["languageSource"] == "api"


def test_detection_recognises_other_languages_and_keeps_english():
    detect = rsp_app._detect_language
    assert detect("ACI-OS Security Assurance Framework: Khung bảo đảm " + VIETNAMESE) == ("vi", 0.95)
    assert detect(RUSSIAN) == ("ru", 0.95)
    assert detect(UKRAINIAN) == ("uk", 0.95)
    assert detect(GREEK) == ("el", 0.95)
    assert detect(POLISH)[0] == ""  # not English; RSP does not guess which language
    assert detect(ENGLISH)[0] == "en"
    assert detect(ENGLISH_WITH_SYMBOLS)[0] == "en"  # Greek symbols and a Vietnamese name stay English


def test_language_rule_guesses_again_for_runs_saved_with_a_wrong_guess():
    codes = {"language": "EC11"}
    papers = {
        "vi": {"title": "ACI-OS Security Assurance Framework", "abstract": VIETNAMESE,
               "language": "en", "languageSource": "detected", "languageConfidence": 0.65},
        "en": {"title": "Assurance cases with LLMs", "abstract": ENGLISH,
               "language": "en", "languageSource": "detected", "languageConfidence": 0.95},
        "api": {"title": "Assurance cases with LLMs", "abstract": VIETNAMESE, "language": "en", "languageSource": "api"},
    }
    findings = rsp_app._agent_rule_findings(papers, codes)
    assert findings["vi"]["rule"] == "EC11" and '"vi"' in findings["vi"]["reason"]
    assert "en" not in findings
    assert "api" not in findings  # a language the database gave is not second-guessed
