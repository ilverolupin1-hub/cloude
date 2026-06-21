import React from "react";

const CategoryNav = ({ categories, active, onSelect }) => {
    return (
        <div className="border-y border-[#E5DDCB] bg-[#F9F6F0]/70 backdrop-blur" data-testid="category-nav">
            <div className="max-w-7xl mx-auto px-6 py-4 flex items-center gap-2 overflow-x-auto">
                <button
                    onClick={() => onSelect(null)}
                    className={`shrink-0 px-4 py-2 rounded-sm font-mono text-xs uppercase tracking-wider transition-all border ${
                        !active
                            ? "bg-[#1C1C1A] text-white border-[#1C1C1A]"
                            : "bg-transparent text-[#1C1C1A] border-[#E5DDCB] hover:border-[#1C1C1A]"
                    }`}
                    data-testid="category-all"
                >
                    Tutti
                </button>
                {categories.map((c) => (
                    <button
                        key={c.id}
                        onClick={() => onSelect(c.id)}
                        className={`shrink-0 px-4 py-2 rounded-sm font-mono text-xs uppercase tracking-wider transition-all border ${
                            active === c.id
                                ? "bg-[#2C402B] text-white border-[#2C402B]"
                                : "bg-transparent text-[#1C1C1A] border-[#E5DDCB] hover:border-[#2C402B]"
                        }`}
                        data-testid={`category-${c.slug}`}
                    >
                        {c.name}
                    </button>
                ))}
            </div>
        </div>
    );
};

export default CategoryNav;
