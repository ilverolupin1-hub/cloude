import React from "react";
import "./App.css";
import { HashRouter, Routes, Route } from "react-router-dom";
import { Toaster } from "sonner";
import { CartProvider } from "./contexts/CartContext";
import { InstallAppProvider } from "./hooks/useInstallApp";
import { InstallGuideModal } from "./components/InstallApp";
import Home from "./pages/Home";

function App() {
    return (
        <div className="App">
            <InstallAppProvider>
                <CartProvider>
                    <HashRouter>
                        <Routes>
                            <Route path="/" element={<Home />} />
                        </Routes>
                    </HashRouter>
                    <Toaster position="top-right" richColors />
                    <InstallGuideModal />
                </CartProvider>
            </InstallAppProvider>
        </div>
    );
}

export default App;
