#!/usr/bin/env python3
"""
Test script to validate the Cloudflare Images Migration Tool setup
"""

import sys
import os
from pathlib import Path

# Add src to path
sys.path.insert(0, os.path.join(os.path.dirname(__file__), 'src'))

def test_imports():
    """Test if all required modules can be imported."""
    print("Testing imports...")
    
    try:
        from src.config import Config
        from src.logger import setup_logger
        from src.utils import validate_path
        from src.parsers import ParserRegistry
        from src.cloudflare_client import CloudflareImagesClient
        from src.migrator import ImageMigrator
        print("✓ All modules imported successfully")
    except ImportError as e:
        print(f"✗ Import error: {e}")
        return False
    
    return True

def test_dependencies():
    """Test if all required dependencies are installed."""
    print("Testing dependencies...")
    
    required_packages = [
        'requests', 'click', 'python-dotenv', 'colorama',
        'tqdm', 'PIL', 'validators', 'yaml', 'bs4', 'lxml'
    ]
    
    missing_packages = []
    
    for package in required_packages:
        try:
            if package == 'PIL':
                import PIL
            elif package == 'bs4':
                import bs4
            elif package == 'yaml':
                import yaml
            else:
                __import__(package)
            print(f"✓ {package}")
        except ImportError:
            print(f"✗ {package} - MISSING")
            missing_packages.append(package)
    
    if missing_packages:
        print(f"\nMissing packages: {', '.join(missing_packages)}")
        print("Run: pip install -r requirements.txt")
        return False
    
    return True

def test_configuration():
    """Test configuration loading."""
    print("Testing configuration...")
    
    try:
        from src.config import Config
        
        # Test default configuration
        config = Config()
        print("✓ Default configuration loaded")
        
        # Test configuration validation (should fail without credentials)
        if not config.validate():
            print("✓ Configuration validation correctly failed (no credentials)")
        else:
            print("! Configuration validation passed (credentials may be set)")
        
        # Test with dummy credentials
        config = Config(account_id="test", api_token="test")
        print("✓ Configuration with parameters loaded")
        
    except Exception as e:
        print(f"✗ Configuration test failed: {e}")
        return False
    
    return True

def test_parsers():
    """Test image reference parsers."""
    print("Testing parsers...")
    
    try:
        from src.parsers import ParserRegistry, HTMLParser, CSSParser
        
        registry = ParserRegistry()
        print(f"✓ Parser registry created with {len(registry.parsers)} parsers")
        
        # Test HTML parser
        html_parser = HTMLParser()
        test_html = '<img src="test.jpg" alt="test">'
        
        # Create a temporary file for testing
        test_file = Path("test.html")
        test_file.write_text(test_html)
        
        refs = html_parser.parse(test_file, test_html)
        test_file.unlink()  # Clean up
        
        if refs:
            print(f"✓ HTML parser found {len(refs)} references")
        else:  
            print("! HTML parser found no references (may be normal)")
        
    except Exception as e:
        print(f"✗ Parser test failed: {e}")
        return False
    
    return True

def test_utilities():
    """Test utility functions."""
    print("Testing utilities...")
    
    try:
        from src.utils import is_url, sanitize_filename, get_file_hash
        
        # Test URL validation
        assert is_url("https://example.com/image.jpg") == True
        assert is_url("not-a-url") == False
        print("✓ URL validation working")
        
        # Test filename sanitization
        sanitized = sanitize_filename("test<>file.jpg")
        assert "<" not in sanitized and ">" not in sanitized
        print("✓ Filename sanitization working")
        
        # Test file hash (create a temporary file)
        test_file = Path("test_hash.txt")
        test_file.write_text("test content")
        hash_result = get_file_hash(test_file)
        test_file.unlink()
        
        assert hash_result and len(hash_result) == 32  # MD5 hash length
        print("✓ File hashing working")
        
    except Exception as e:
        print(f"✗ Utilities test failed: {e}")
        return False
    
    return True

def test_logging():
    """Test logging setup."""
    print("Testing logging...")
    
    try:
        from src.logger import setup_logger, ProgressLogger
        
        logger = setup_logger(verbose=True)
        logger.info("Test log message")
        print("✓ Logger setup working")
        
        progress_logger = ProgressLogger(logger)
        progress_logger.log_file_processed("test.html", 5)
        print("✓ Progress logger working")
        
    except Exception as e:
        print(f"✗ Logging test failed: {e}")
        return False
    
    return True

def create_sample_test_files():
    """Create sample files for testing the migration tool."""
    print("Creating sample test files...")
    
    try:
        # Create test directory
        test_dir = Path("test_project")
        test_dir.mkdir(exist_ok=True)
        
        # Create sample HTML file
        html_content = '''<!DOCTYPE html>
<html>
<head>
    <title>Test Page</title>
    <style>
        body { background-image: url('images/bg.jpg'); }
    </style>
</head>
<body>
    <img src="images/logo.png" alt="Logo">
    <img src="https://example.com/external.jpg" alt="External">
</body>
</html>'''
        
        (test_dir / "index.html").write_text(html_content)
        
        # Create sample CSS file
        css_content = '''
.hero {
    background: url('./images/hero.jpg') no-repeat center;
}
.icon {
    background: url("./images/icon.svg");
}
'''
        (test_dir / "styles.css").write_text(css_content)
        
        # Create sample Markdown file
        md_content = '''# Test Document

![Sample Image](images/sample.png)

This is a test document with an image reference.
'''
        (test_dir / "README.md").write_text(md_content)
        
        # Create images directory (empty for now)
        (test_dir / "images").mkdir(exist_ok=True)
        
        print(f"✓ Sample test files created in {test_dir}")
        print("You can test the migration tool with: python main.py test_project --dry-run")
        
    except Exception as e:
        print(f"✗ Failed to create sample files: {e}")
        return False
    
    return True

def main():
    """Run all tests."""
    print("Cloudflare Images Migration Tool - Setup Test")
    print("=" * 50)
    
    tests = [
        ("Dependencies", test_dependencies),
        ("Imports", test_imports),
        ("Configuration", test_configuration),
        ("Parsers", test_parsers),
        ("Utilities", test_utilities),
        ("Logging", test_logging),
    ]
    
    passed = 0
    total = len(tests)
    
    for test_name, test_func in tests:
        print(f"\n{test_name}:")
        print("-" * 20)
        if test_func():
            passed += 1
            print(f"✓ {test_name} passed")
        else:
            print(f"✗ {test_name} failed")
    
    print("\n" + "=" * 50)
    print(f"Test Results: {passed}/{total} tests passed")
    
    if passed == total:
        print("🎉 All tests passed! The tool is ready to use.")
        
        # Offer to create sample files
        response = input("\nWould you like to create sample test files? (y/n): ")
        if response.lower().startswith('y'):
            create_sample_test_files()
    else:
        print("⚠️  Some tests failed. Please check the requirements and setup.")
        return 1
    
    return 0

if __name__ == "__main__":
    sys.exit(main()) 